"""Read back and decode what the diagnostic starter (diag.c) recorded.

Everything here goes through one callable, peek(addr, n) -> bytes, that returns n <= 64
bytes of the camera's RAM: vendor request 0xDA on a camera, Bench.control on the bench.
The layout is diag.c's; keep the two in step.
"""
from __future__ import annotations

import struct

PEEK = 0xDA          # IN, wValue = address, wLength <= 64
MARK = 0xDB          # OUT, wValue = mode, wIndex = flags
MODE_BYTES, MODE_COUNTER, MODE_PACE = 0, 1, 0x80   # PACE: as slow as the starter
F_CLEAR, F_REARM, F_RECONNECT = 1, 2, 4

HIST, SNAP, STATS, LOG, RING = 0x1000, 0x1200, 0x1220, 0x1400, 0x2000
LOG_MAX = 192
RING_SIZE = 0x2000

# (name, offset from SNAP, struct format)
STAT_FIELDS = [
    ("loops", 0x20, "I"), ("setups", 0x24, "H"), ("bus_resets", 0x26, "H"),
    ("suspends", 0x28, "H"), ("hsgrants", 0x2A, "H"), ("peeks", 0x2C, "H"),
    ("marks", 0x2E, "H"), ("packets", 0x30, "H"), ("bytes", 0x32, "I"), ("zlps", 0x36, "H"),
    ("odd_sizes", 0x38, "H"), ("max_bc", 0x3A, "H"), ("min_bc", 0x3C, "H"),
    ("aptr_mismatch", 0x3E, "H"), ("events", 0x40, "I"), ("good", 0x44, "I"),
    ("anomalies", 0x48, "H"), ("breaks", 0x4A, "H"), ("expect", 0x4C, "H"),
    ("sum1", 0x4E, "H"), ("sum2", 0x50, "H"), ("decoded", 0x52, "I"), ("log_n", 0x56, "H"),
    ("log_lost", 0x58, "H"), ("frame_reset", 0x5A, "H"), ("frame_first", 0x5C, "H"),
    ("frame_last", 0x5E, "H"), ("mode", 0x60, "B"), ("usbcs", 0x61, "B"),
    ("inconsistent", 0x62, "H"), ("packets_logged", 0x64, "H"), ("frame_now", 0x66, "H"),
]
EV_NAMES = {1: "start", 2: "setup", 3: "bus_reset", 4: "suspend", 5: "packet", 6: "anomaly",
            7: "break", 8: "mark", 9: "hsgrant"}
POWERON_REGS = ["EP2CS", "EP2468STAT", "EP2BCH", "EP2BCL", "EP2CFG", "EP2FIFOCFG", "USBCS",
                "CPUCS", "AUTOPTRSETUP", "AUTOPTRH2", "AUTOPTRL2", "REVCTL", "EP4CS", "EP6CS",
                "SUDPTRCTL", "REVID"]


def read_mem(peek, addr: int, n: int) -> bytes:
    out = b""
    while len(out) < n:
        k = min(64, n - len(out))
        got = bytes(peek(addr + len(out), k))
        if len(got) != k:
            raise IOError("peek at 0x%04X returned %d of %d bytes" % (addr + len(out), len(got), k))
        out += got
    return out


def ep2cs(v: int) -> str:
    """EP2CS decoded: NPAK (packets the CPU holds), FULL, EMPTY, STALL."""
    bits = [f"npak={(v >> 4) & 7}"]
    bits += [name for bit, name in ((3, "full"), (2, "empty"), (0, "stall")) if v >> bit & 1]
    return f"{v:02x} ({' '.join(bits)})"


def ep2stat(v: int) -> str:
    """EP2468STAT, EP2's two bits: bit 0 empty, bit 1 full."""
    return f"{v:02x} (ep2 {'empty' if v & 1 else 'NOT empty'}{', full' if v & 2 else ''})"


def ep2_state(b: bytes) -> dict:
    d = {"EP2CS": ep2cs(b[0]), "EP2468STAT": ep2stat(b[1])}
    if len(b) >= 4:
        d["EP2BC"] = b[2] << 8 | b[3]
    return d


def snapshot(peek) -> dict:
    s = read_mem(peek, SNAP, 0x20)
    if s[:2] != b"DG":
        raise IOError("no diagnostic starter at this address (magic %r)" % s[:2])
    regs = dict(zip(POWERON_REGS, s[4:20]))
    return {
        "version": s[2],
        "power_on": {k: f"{v:02x}" for k, v in regs.items()},
        "power_on_ep2": ep2_state(s[4:8]),
        "after_reconnect": ep2_state(s[0x14:0x18]),
        "after_skip1": ep2_state(s[0x18:0x1C]),
        "after_skip2": ep2_state(s[0x1C:0x20]),
    }


def stats(peek) -> dict:
    raw = read_mem(peek, SNAP, 0x68)
    d = {name: struct.unpack_from("<" + fmt, raw, off)[0] for name, off, fmt in STAT_FIELDS}
    for k in ("frame_reset", "frame_first", "frame_last", "frame_now"):
        d[k] &= 0x7FF
    d["high_speed"] = bool(d["usbcs"] & 0x80)
    return d


def hist(peek) -> dict:
    raw = read_mem(peek, HIST, 260)
    h = struct.unpack("<130H", raw)
    out = {str(i * 4): n for i, n in enumerate(h[:129]) if n}
    if h[129]:
        out["odd"] = h[129]
    return out


def decode_event(e: bytes) -> dict:
    t, mf, fh, fl = e[:4]
    p = e[4:]
    d = {"type": EV_NAMES.get(t, f"?{t}"), "frame": (fh << 8 | fl) & 0x7FF, "uframe": mf & 7}
    if t == 1:
        d["regs"] = {k: f"{v:02x}" for k, v in zip(POWERON_REGS, p)}
    elif t == 2:
        rt, rq, wv, wi, wl = struct.unpack_from("<BBHHH", p)
        d.update(setup=p[:8].hex(" "), bmRequestType=f"{rt:02x}", bRequest=rq, wValue=f"{wv:04x}",
                 wIndex=wi, wLength=wl, USBCS=f"{p[8]:02x}", EP2CS=ep2cs(p[9]),
                 EP2468STAT=ep2stat(p[10]), EP0CS=f"{p[11]:02x}")
        d["what"] = setup_name(rt, rq, wv, wi)
    elif t in (3, 4, 9):
        d.update(USBCS=f"{p[0]:02x}", **ep2_state(p[1:5]))
    elif t == 5:
        d.update(EP2CS=ep2cs(p[0]), EP2468STAT=ep2stat(p[1]), EP2BC=p[2] << 8 | p[3],
                 packet=p[4] | p[5] << 8, next_buffer_byte0=f"{p[6]:02x}",
                 first_bytes_by_autopointer=p[7:10].hex(" "),
                 after_skip=ep2_state(bytes([p[10], p[11]])))
    elif t == 6:
        d.update(event=p[0] | p[1] << 8 | p[2] << 16, raw=p[3:7].hex(" "), packet=p[7] | p[8] << 8,
                 index_in_packet=p[9], EP2BC=p[10] << 8 | p[11], meaning=midi_name(p[3:7]))
    elif t == 7:
        d.update(event=p[0] | p[1] << 8 | p[2] << 16, got=p[3] | p[4] << 8,
                 expected=p[5] | p[6] << 8, packet=p[7] | p[8] << 8, index_in_packet=p[9],
                 EP2BC=p[10] << 8 | p[11])
    elif t == 8:
        d.update(mode=p[0], flags=p[1])
        if p[1] & (F_REARM | F_RECONNECT):
            d.update(before=ep2_state(p[2:6]), after_skip1=ep2_state(p[6:8]),
                     after_skip2=ep2_state(p[8:12]))
    return d


def setup_name(rt: int, rq: int, wv: int, wi: int) -> str:
    std = {0: "GET_STATUS", 1: "CLEAR_FEATURE", 3: "SET_FEATURE", 5: "SET_ADDRESS",
           6: "GET_DESCRIPTOR", 7: "SET_DESCRIPTOR", 8: "GET_CONFIGURATION",
           9: "SET_CONFIGURATION", 10: "GET_INTERFACE", 11: "SET_INTERFACE", 12: "SYNCH_FRAME"}
    kind = (rt >> 5) & 3
    if kind == 0:
        name = std.get(rq, f"standard {rq}")
        if rq == 6:
            name += " " + {1: "device", 2: "config", 3: "string", 6: "qualifier",
                           7: "other-speed", 15: "BOS"}.get(wv >> 8, f"type {wv >> 8}")
        return name
    return f"{['standard', 'class', 'vendor', 'reserved'][kind]} {rq:#04x}"


def midi_name(ev: bytes) -> str:
    """What a USB-MIDI 1.0 event packet (4 bytes) carries."""
    cin = ev[0] & 15
    names = {0: "misc (reserved)", 1: "cable event (reserved)", 2: "2-byte system common",
             3: "3-byte system common", 4: "SysEx start/continue", 5: "1-byte system / SysEx end",
             6: "SysEx end (2 bytes)", 7: "SysEx end (3 bytes)", 8: "note off", 9: "note on",
             10: "poly pressure", 11: "control change", 12: "program change",
             13: "channel pressure", 14: "pitch bend", 15: "single byte"}
    s = f"cable {ev[0] >> 4}, {names[cin]}"
    if cin >= 8:
        s += f", status {ev[1]:02x} (channel {(ev[1] & 15) + 1})"
    return s


def log(peek, n: int) -> list[dict]:
    n = min(n, LOG_MAX)
    raw = read_mem(peek, LOG, n * 16)
    return [decode_event(raw[i * 16:i * 16 + 16]) for i in range(n)]


def ring(peek, decoded: int) -> bytes:
    """The last min(decoded, 8192) decoded bytes, oldest first."""
    n = min(decoded, RING_SIZE)
    raw = read_mem(peek, RING, RING_SIZE)
    start = (decoded - n) % RING_SIZE
    return (raw[start:] + raw[:start])[:n]


def sums(data: bytes) -> tuple[int, int]:
    """diag.c's running sums over decoded bytes: s1 += d; s2 += s1 (mod 65536)."""
    s1 = s2 = 0
    for d in data:
        s1 = (s1 + d) & 0xFFFF
        s2 = (s2 + s1) & 0xFFFF
    return s1, s2


def read_all(peek, with_ring: bool = False) -> dict:
    st = stats(peek)
    out = {"stats": st, "packet_sizes": hist(peek), "log": log(peek, st["log_n"])}
    if with_ring:
        out["ring"] = ring(peek, st["decoded"])
    return out


def compare(sent: bytes, got: dict) -> dict:
    """How the decoded stream compares with what the host sent (byte mode)."""
    st = got["stats"]
    s1, s2 = sums(sent)
    res = {"sent": len(sent), "decoded": st["decoded"],
           "sums_match": (st["sum1"], st["sum2"]) == (s1, s2)}
    if "ring" in got:
        tail = got["ring"]
        exp = sent[-len(tail):] if tail else b""
        res["last_bytes_match"] = tail == exp
        if tail != exp:
            k = next((i for i in range(min(len(tail), len(exp))) if tail[i] != exp[i]), None)
            res["first_difference_in_last_bytes"] = k
    return res


# --- the run: the same steps on a camera (hw/starter_try.py diag) and on the bench -----------

PHASES = ("idle", "counter", "firmware", "firmware-paced", "rearm", "reconnect")


def pitch_bends(values) -> list[list[int]]:
    return [[0xE0, v & 0x7F, (v >> 7) & 0x7F] for v in values]


def firmware_messages(fw: bytes) -> list[list[int]]:
    """What starter_try.py send sends, without the go message: one pitch bend a byte,
    bit 7 in the high byte (mkc2.midi_messages)."""
    return [[0xE0, v & 0x7F, v >> 7] for v in fw]


def go_message(fw: bytes) -> list[int]:
    """The starter's go message (mkc2.midi_messages): channel 16, carrying the check s2."""
    s1 = s2 = 0
    for d in fw:
        s1 = (s1 + d) & 0xFF
        s2 = (s2 + s1) & 0xFF
    return [0xEF, s2 & 0x7F, s2 >> 7]


def summary(got: dict) -> dict:
    """The short form of read_all's answer, for printing."""
    st = got["stats"]
    keep = ("loops", "setups", "bus_resets", "suspends", "hsgrants", "peeks", "marks", "packets",
            "bytes", "zlps", "odd_sizes", "max_bc", "min_bc", "aptr_mismatch", "events", "good",
            "anomalies", "breaks", "decoded", "log_n", "log_lost", "inconsistent", "high_speed")
    out = {"stats": {k: st[k] for k in keep}, "packet_sizes": got["packet_sizes"]}
    lg = got["log"]
    kinds: dict[str, int] = {}
    for e in lg:
        kinds[e["type"]] = kinds.get(e["type"], 0) + 1
    out["logged"] = kinds
    out["setups"] = [f'{e["what"]} ({e["setup"]})' for e in lg if e["type"] == "setup"]
    an = [e for e in lg if e["type"] == "anomaly"]
    if an:
        patterns: dict[str, int] = {}
        for e in an:
            patterns[e["raw"]] = patterns.get(e["raw"], 0) + 1
        out["anomalies"] = {"by_bytes": dict(sorted(patterns.items(), key=lambda kv: -kv[1])[:12]),
                            "first": [{k: e[k] for k in ("event", "raw", "meaning", "packet",
                                                         "index_in_packet", "EP2BC")} for e in an[:8]]}
    br = [e for e in lg if e["type"] == "break"]
    if br:
        out["breaks"] = [{k: e[k] for k in ("event", "got", "expected", "packet", "index_in_packet",
                                            "EP2BC")} for e in br[:12]]
    other = [e for e in lg if e["type"] in ("bus_reset", "suspend", "hsgrant", "mark")]
    if other:
        out["usb_events"] = other[:12]
    pk = [e for e in lg if e["type"] == "packet"]
    if pk:
        out["first_packets"] = [{k: e[k] for k in ("packet", "EP2BC", "EP2CS", "EP2468STAT",
                                                   "after_skip")} for e in pk[:4]]
    return out


def run(peek, mark, send, wait, fw: bytes, phases=PHASES, idle_s: float = 20.0,
        note=print, res: dict | None = None) -> dict:
    """Run the diagnostic's phases against a camera (or the bench) running diag.c.

    peek(addr, n) -> bytes and mark(mode, flags) are the two vendor requests;
    send(messages) sends MIDI messages (lists of 2-3 bytes) the way the host under test
    does; wait(seconds) lets time pass. Returns everything, full logs included; summary()
    shortens each phase for printing. Results go into res as they come, so a caller that
    passes its own dict keeps what was read before a failure."""
    res = {} if res is None else res
    res["snapshot"] = snapshot(peek)
    res["at_start"] = read_all(peek)
    note("diag: running; snapshot read")
    for ph in phases:
        note(f"diag: phase {ph}")
        if ph == "idle":
            mark(MODE_BYTES, F_CLEAR)
            wait(idle_s)
            res[ph] = read_all(peek)
        elif ph == "counter":
            mark(MODE_COUNTER, F_CLEAR)
            wait(0.3)
            send(pitch_bends(range(16384)))
            wait(1.0)
            res[ph] = read_all(peek)
        elif ph in ("firmware", "firmware-paced"):
            mark(MODE_BYTES | (MODE_PACE if ph.endswith("paced") else 0), F_CLEAR)
            wait(0.3)
            send(firmware_messages(fw))
            wait(1.0)
            got = read_all(peek, with_ring=True)
            got["compare"] = compare(fw, got)
            send([go_message(fw)])
            wait(0.5)
            after = read_all(peek)
            got["after_go"] = {"anomalies": after["stats"]["anomalies"] - got["stats"]["anomalies"],
                               "log": after["log"][got["stats"]["log_n"]:]}
            got["ring"] = got["ring"].hex()
            res[ph] = got
        elif ph == "rearm":
            mark(MODE_BYTES, F_CLEAR | F_REARM)
            wait(0.5)
            res[ph] = read_all(peek)
        elif ph == "reconnect":
            mark(MODE_BYTES, F_CLEAR | F_RECONNECT)
            wait(3.0)
            res[ph] = read_all(peek)
        else:
            raise ValueError(f"unknown phase {ph}")
    return res
