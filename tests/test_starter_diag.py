"""The diagnostic starter (starter/diag.c) on the bench.

It is loaded into RAM with 0xA0, like the starter's RAM run, and must

* enumerate exactly as the starter does (same descriptors),
* record the EP2 state it starts in and what the two SKIP writes do,
* count and keep what arrives on EP2 without ever starting anything,
* log every event that is not a channel-1 pitch bend, and every break in a count,
* answer 0xDA (read RAM) and 0xDB (mark, clear, re-arm, reconnect) as diagread expects.
"""
from __future__ import annotations

import random
import shutil
import struct
import subprocess
import sys

import pytest

import fx2bench as F
from pm import ROOT

sys.path.insert(0, str(ROOT / "starter"))
import diagread as D  # noqa: E402
import mkc2  # noqa: E402

STOCK = F.default_eeprom()
GO = bytes([0x09, 0x90, 0x3C, 0x7F])


@pytest.fixture(scope="session")
def diag_ihx(tmp_path_factory):
    src = ROOT / "starter" / "diag.c"
    built = ROOT / "build" / "starter-diag.ihx"
    if built.exists() and built.stat().st_mtime >= src.stat().st_mtime:
        return built
    if not shutil.which("sdcc"):
        pytest.skip("sdcc not installed and build/starter-diag.ihx not built")
    subprocess.run(["make", "-C", str(ROOT), "build/starter-diag.ihx"], check=True,
                   capture_output=True)
    return built


@pytest.fixture(scope="session")
def starter_ihx():
    p = ROOT / "build" / "starter.ihx"
    if not p.exists():
        pytest.skip("build/starter.ihx not built (make starter)")
    return p.read_text()


def ram_run(diag_ihx, seed=1) -> F.Bench:
    """A stock camera after 0xA0 put the program in RAM and released the CPU."""
    b = F.Bench(F.load_hex(diag_ihx), eeprom=STOCK)
    rnd = random.Random(seed)
    for a in range(0xF000, 0xF400):
        b.x[a] = rnd.randrange(256)              # undefined at power-on
    b.x[0xE690], b.x[0xE691] = rnd.randrange(3), rnd.randrange(256)
    b.L.fx2_setv(b.m, 20, 1)                     # EP2 OUT, both buffers the CPU's
    b.power_on()
    return b


def peek_fn(b: F.Bench):
    def peek(addr, n):
        r = b.control(0xC0, D.PEEK, addr, 0, n)
        assert r.ok, r
        return r.data
    return peek


def mark(b: F.Bench, mode=0, flags=D.F_CLEAR):
    assert b.control(0x40, D.MARK, mode, flags, b"").ok


def send(b: F.Bench, stream: bytes, sizes=(512,)):
    i = k = 0
    while i < len(stream):
        n = sizes[k % len(sizes)]
        assert b.ep2_out(stream[i:i + n], timeout_ms=50), "EP2 stopped taking packets at %d" % i
        i += n
        k += 1
    assert b.run_until(lambda: b.L.fx2_get(b.m, 21) == 0, 50), "the CPU did not take the last packet"
    return k


def pb(v: int) -> bytes:
    return bytes([0x0E, 0xE0, v & 0x7F, (v >> 7) & 0x7F])


def in_diag(b: F.Bench) -> bool:
    return b.L.fx2_pc(b.m) < 0x1000


def test_enumerates_exactly_like_the_starter(diag_ihx, starter_ihx):
    b = ram_run(diag_ihx)
    s = mkc2.read_ihx(starter_ihx)
    blob = bytes(s.get(a, 0) for a in range(0x3E00, 0x3F00))
    at = blob.index(mkc2.DEVICE_DESCRIPTOR_HEAD)
    dev = blob[at:at + 18]
    conf = blob[at + 18:at + 18 + 63]
    assert conf[:2] == b"\x09\x02" and conf[2] == 63
    assert b.descriptors["device"] == dev
    assert b.descriptors["config"] == conf
    assert b.configured
    assert b.control(0x80, 0, 0, 0, 2).status == "stall", "GET_STATUS stalled, as the starter"
    assert b.get_descriptor(6, 0, 10).status == "stall", "no qualifier, as the starter"


def test_records_how_it_started(diag_ihx):
    b = ram_run(diag_ihx)
    peek = peek_fn(b)
    snap = D.snapshot(peek)
    assert snap["power_on"]["EP2CS"] == "28" and snap["power_on"]["EP2CFG"] == "a2"
    assert snap["power_on"]["AUTOPTRSETUP"] == "06"
    assert "npak=2" in snap["after_reconnect"]["EP2CS"]
    assert "npak=1" in snap["after_skip1"]["EP2CS"]
    assert "npak=0" in snap["after_skip2"]["EP2CS"] and "ep2 empty" in snap["after_skip2"]["EP2468STAT"]
    st = D.stats(peek)
    assert st["loops"] > 0 and st["high_speed"]
    assert st["bus_resets"] >= 1 and st["setups"] >= 5 and st["packets"] == 0
    kinds = [e["type"] for e in D.log(peek, st["log_n"])]
    assert kinds[0] == "start" and "bus_reset" in kinds and "hsgrant" in kinds
    setups = [e["what"] for e in D.log(peek, st["log_n"]) if e["type"] == "setup"]
    assert "GET_DESCRIPTOR device" in setups and "SET_CONFIGURATION" in setups
    assert b.ep2_out_bad_releases == 0


@pytest.mark.parametrize("sizes", [(512,), (4, 508, 64, 256, 260, 124)], ids=["full", "mixed"])
def test_keeps_what_arrives_and_never_starts_it(diag_ihx, firmware, sizes):
    b = ram_run(diag_ihx)
    peek = peek_fn(b)
    mem = F.load_hex(firmware)
    fw = bytes(mem.get(a, 0) for a in range(max(mem) + 1))
    strays = [bytes([0x0F, 0xF8, 0, 0]), bytes([0x04, 0xF0, 0x7E, 0x7F]), bytes([0x0E, 0xE1, 1, 2]),
              bytes([0x0E, 0xE0, 0x80, 0])]
    stream = bytearray()
    for i, v in enumerate(fw):
        stream += pb(v & 0x7F | (v >> 7) << 7)
        if i in (100, 5000, 9000, len(fw) - 1):
            stream += strays[[100, 5000, 9000, len(fw) - 1].index(i)]
    dc = b.disconnect_count
    mark(b)
    send(b, bytes(stream), sizes)
    send(b, GO)
    b.run_ms(5)
    assert in_diag(b) and b.disconnect_count == dc, "the diagnostic never starts anything"
    got = D.read_all(peek, with_ring=True)
    st = got["stats"]
    assert st["events"] == len(fw) + len(strays) + 1
    assert st["good"] == len(fw) and st["anomalies"] == len(strays) + 1
    cmp = D.compare(fw, got)
    assert cmp["decoded"] == len(fw) and cmp["sums_match"] and cmp["last_bytes_match"]
    anomalies = [e for e in got["log"] if e["type"] == "anomaly"]
    assert [bytes.fromhex(e["raw"]) for e in anomalies] == strays + [GO]
    assert anomalies[0]["event"] == 101
    assert st["aptr_mismatch"] == 0 and st["inconsistent"] == 0
    assert sum(got["packet_sizes"].values()) == st["packets"]
    assert b.ep2_out_bad_releases == 0


def test_counter_mode_logs_every_break(diag_ihx):
    b = ram_run(diag_ihx)
    peek = peek_fn(b)
    vals = list(range(0, 3000))
    del vals[1000]                       # a dropped message
    vals.insert(2000, vals[1999])        # a repeated one
    mark(b, mode=D.MODE_COUNTER)
    send(b, b"".join(pb(v) for v in vals), (64, 512, 128))
    got = D.read_all(peek)
    breaks = [(e["got"], e["expected"]) for e in got["log"] if e["type"] == "break"]
    assert breaks == [(1001, 1000), (2000, 2001)]
    assert got["stats"]["breaks"] == 2 and got["stats"]["expect"] == 3000


def test_rearm_and_reconnect_experiments(diag_ihx):
    b = ram_run(diag_ihx)
    peek = peek_fn(b)
    mark(b, flags=D.F_CLEAR | D.F_REARM)
    b.run_ms(2)
    ev = [e for e in D.log(peek, D.stats(peek)["log_n"]) if e["type"] == "mark"][-1]
    assert "npak=0" in ev["before"]["EP2CS"]
    assert b.ep2_out_bad_releases == 2, "two SKIPs with no buffer to give back"
    dc = b.disconnect_count
    mark(b, flags=D.F_CLEAR | D.F_RECONNECT)
    assert b.run_until(lambda: b.disconnect_count > dc and b.usb_connected and b.configured, 3000)
    st = D.stats(peek)
    assert st["bus_resets"] >= 1 and st["marks"] == 1
    assert in_diag(b)


@pytest.mark.parametrize("mode", [D.MODE_BYTES, D.MODE_BYTES | D.MODE_PACE])
def test_takes_events_about_as_fast_as_the_starter(diag_ihx, mode):
    """The starter takes a 512-byte packet in about 9.5 us an event (12 MHz). The diagnostic
    must not be much slower, or the host would see a different device; paced, it should be
    close to the starter's time."""
    b = ram_run(diag_ihx)
    mark(b, mode=mode)
    b.run_ms(30)                         # clearing the log takes a few ms
    t0 = b.now_us()
    send(b, b"".join(pb(i) for i in range(128 * 40)))
    per_event_us = (b.now_us() - t0) / (128 * 40)
    print("diag mode %#x: %.1f us per event" % (mode, per_event_us))
    if mode & D.MODE_PACE:
        assert 8.5 < per_event_us < 11
    else:
        assert per_event_us < 9.5


def usb_midi(messages, per_packet: int):
    """Channel messages as a USB-MIDI host driver sends them: 4 bytes each (CIN = status
    high nibble), per_packet events to a bulk packet."""
    evs = b"".join(bytes([m[0] >> 4, *m, *([0] * (3 - len(m)))]) for m in messages)
    n = per_packet * 4
    return [evs[i:i + n] for i in range(0, len(evs), n)]


def test_the_host_run_on_the_bench(diag_ihx, firmware):
    """diagread.run, which hw/starter_try.py diag runs against the camera, on the bench:
    every phase completes and reads back what it should."""
    b = ram_run(diag_ihx)
    mem = F.load_hex(firmware)
    fw = bytes(mem.get(a, 0) for a in range(max(mem) + 1))

    def send(messages):
        for pkt in usb_midi(messages, 128):
            assert b.ep2_out(pkt, timeout_ms=50)

    def do_mark(mode, flags):
        mark(b, mode, flags)

    res = D.run(peek_fn(b), do_mark, send, lambda s: b.run_ms(s * 1000), fw, idle_s=0.05,
                note=lambda s: None)
    assert res["snapshot"]["power_on"]["EP2CS"] == "28"
    assert res["idle"]["stats"]["packets"] == 0
    c = res["counter"]["stats"]
    assert c["good"] == 16384 and c["breaks"] == 0 and c["anomalies"] == 0
    for ph in ("firmware", "firmware-paced"):
        f = res[ph]
        assert f["compare"] == {"sent": len(fw), "decoded": len(fw), "sums_match": True,
                                "last_bytes_match": True}
        assert f["after_go"]["anomalies"] == 1
        s2 = mkc2.check_sums(fw)[1]
        assert f["after_go"]["log"][0]["raw"] == bytes([0x0E, 0xEF, s2 & 0x7F, s2 >> 7]).hex(" ")
    assert "npak=0" in [e for e in res["rearm"]["log"] if e["type"] == "mark"][0]["before"]["EP2CS"]
    rc = res["reconnect"]["stats"]
    assert rc["bus_resets"] >= 1 and rc["setups"] >= 5
    for ph in D.PHASES:
        D.summary(res[ph])                       # prints without trouble
    assert in_diag(b)
