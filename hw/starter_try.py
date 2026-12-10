"""Try the MIDI starter (starter/README.md) on a real PoleMaster without writing its EEPROM.

    python hw/starter_try.py all        # everything below, in order
    python hw/starter_try.py load       # starter into RAM with 0xA0; it comes back as MIDI
    python hw/starter_try.py load --park    # the same with PARK = 1 (starter.asm): see below
    python hw/starter_try.py load --parksof # the same with PARKSOF = 1: parks when SOFs stop
    python hw/starter_try.py load --parkvec # the same with PARKVEC = 1: a restart parks
    python hw/starter_try.py load --parkboth    # PARKSOF and PARKVEC together
    python hw/starter_try.py check      # what the camera is now: ID, interface classes, ports
    python hw/starter_try.py spin       # control test: a 2-byte loop, USB left to the chip
    python hw/starter_try.py spin --after   # after the unplug: CPU back in reset, RAM compared
    python hw/starter_try.py probe      # unplug-timing probe (starter/probe.c), USB left to the chip
    python hw/starter_try.py probe --after  # after the unplug: CPU back in reset, timings decoded
    python hw/starter_try.py send       # OpenPole over CoreMIDI, then the go message
    python hw/starter_try.py eeprom     # full EEPROM backup and size check, through OpenPole
    python hw/starter_try.py watch -s 120   # print USB ID changes (for unplug tests)
    python hw/starter_try.py diag       # the diagnostic starter: what really arrives (below)

The starter goes into RAM only, behind a shim that does what a C2 boot would (RENUM=1,
reconnect): see `mkc2.py --ram-hex`. The EEPROM is only read, with OpenPole's CA
request. Nothing here sends CB or B4 (pmhw refuses them anyway).

`diag` loads starter/diag.c instead: it enumerates exactly as the starter does, but never
starts anything. It records the EP2 state it starts in, every SETUP, bus reset and suspend,
and every USB-MIDI event that arrives, and this script reads that back with vendor request
0xDA (never 0xA0) while it runs these phases (starter/diagread.py):

    idle            nothing sent for --idle seconds: does anything arrive on its own?
    counter         16384 pitch bends counting 0-16383: is anything lost, repeated or reordered?
    firmware        OpenPole exactly as `send` sends it, then the go message
    firmware-paced  the same, with the diagnostic as slow as the starter
    rearm           the starter's two SKIP writes again, with both buffers already armed
    reconnect       disconnect, reconnect and re-arm, as the starter's go does in RAM

It needs a stock camera (unplugged for 30 s or more, back as 1618:0940), and leaves the
diagnostic running: unplug for 30 s or more afterwards.

`load --park` loads build/starter-park.ihx (`make starter-park`): on a USB suspend after
enumeration, which is also what a pulled cable looks like, it hands USB back to the chip
(RENUM = 0). The test is one short unplug (about 3 s) with `watch` running: a camera that
comes back as 1618:0940 with vendor-class (255) interfaces (`check`) is stock again; one
that does not come back, or comes back as anything else, is stuck as before and needs a
long unplug (30 s).

`spin` is the control for that: it loads `sjmp .` at 0x0000 into a stock camera and
releases the CPU. Nothing touches USB, so RENUM stays 0 and the chip's own device keeps
answering exactly as on a stock camera; the only difference from stock is a running CPU.
It saves all 16 KB of RAM (read with the CPU still in reset) first. After one short unplug,
`spin --after` (only if the camera is back as the bare loader) holds the CPU in reset again,
which is the stock state, reads the 16 KB and compares.

`probe` loads starter/probe.c the same way (USB left to the chip, so a short unplug leaves
the camera stock): it times how long the CPU keeps running after the host's SOFs stop and
whether SUSP comes first. To check that SOFs arrive it holds the CPU in reset after 5 s,
reads the probe's status, and releases it again (a 0xA0 read while the CPU runs returns
the code the CPU is fetching, not RAM); the probe then starts over. After one short unplug, `probe --after` holds the CPU in reset,
reads the 16 KB and decodes the timings (starter/probe.py). Its full record goes to
hw/recordings/diag_<time>.json; the summary is printed.

Needs what pmhw needs, plus python-rtmidi for CoreMIDI (`pip install python-rtmidi`),
build/openpole.hex, build/starter.ihx, build/starter-park.ihx and build/starter-diag.ihx
(`make`, `make starter`, `make starter-park`, `make starter-diag`). Each step prints JSON and appends it to hw/recordings/results.jsonl.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "starter"))
import pmhw as P  # noqa: E402
import mkc2  # noqa: E402
import diagread as D  # noqa: E402
import probe as PR  # noqa: E402

OUT = HERE / "recordings"
OUT.mkdir(exist_ok=True)
FIRMWARE = ROOT / "build" / "openpole.hex"
STARTER = ROOT / "build" / "starter.ihx"
STARTER_PARK = ROOT / "build" / "starter-park.ihx"
STARTER_PARKSOF = ROOT / "build" / "starter-parksof.ihx"
STARTER_PARKVEC = ROOT / "build" / "starter-parkvec.ihx"
STARTER_PARKBOTH = ROOT / "build" / "starter-parkboth.ihx"
PROBE = ROOT / "build" / "starter-probe.ihx"
DIAG = ROOT / "build" / "starter-diag.ihx"


def emit(step: str, result: dict):
    result = {"step": "starter-" + step, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), **result}
    print(json.dumps(result, indent=1, default=str), flush=True)
    with open(OUT / "results.jsonl", "a") as f:
        f.write(json.dumps(result, default=str) + "\n")


_PORTS = "import json, rtmidi; print(json.dumps(rtmidi.MidiOut().get_ports()))"


def midi_ports(tries: int = 3) -> list[str]:
    """CoreMIDI's destinations, from a new client each time (its list is then current). The
    client is made in a child process: when CoreMIDI refuses one (error -304, seen
    2026-12-10), python-rtmidi aborts the whole process with an uncaught C++ exception."""
    err = ""
    for i in range(tries):
        r = subprocess.run([sys.executable, "-c", _PORTS], capture_output=True, text=True,
                           timeout=15)
        if r.returncode == 0:
            return json.loads(r.stdout)
        err = (r.stderr or "").strip().splitlines()[-1:] or [f"exit {r.returncode}"]
        time.sleep(0.5 * (i + 1))
    raise RuntimeError(f"CoreMIDI port list failed {tries} times: {err[0]}")


def usb_view() -> str:
    """macOS's own view of the camera (interfaces and classes). Newer macOS lists USB
    devices under SPUSBHostDataType; SPUSBDataType then prints nothing."""
    for kind in ("SPUSBHostDataType", "SPUSBDataType"):
        try:
            out = subprocess.run(["system_profiler", kind], capture_output=True,
                                 text=True, timeout=30).stdout
        except Exception as e:  # noqa: BLE001
            return f"system_profiler failed: {e}"
        lines = out.splitlines()
        for i, l in enumerate(lines):
            if "0x1618" in l or "0x1209" in l:
                return "\n".join(lines[max(0, i - 4):i + 16])
    return "camera not in system_profiler output"


def firmware_bytes(path=FIRMWARE) -> bytes:
    d = {k: v for k, v in P.IntelHex(str(path)).todict().items() if isinstance(k, int)}
    top = max(d) + 1
    if top > 0x3E00:
        raise SystemExit("firmware reaches 0x%04X: it would overwrite the starter" % top)
    return bytes(d.get(a, 0) for a in range(top))


def bare_loader() -> bool:
    """1618:0940 is on the bus as the FX2's own loader (vendor-class interfaces), not as
    the starter or the diagnostic (audio class): only then may it get 0xA0."""
    classes = camera_interface_classes()
    return bool(classes) and all(c == 255 for c in classes)


def step_load(park: bool = False, parksof: bool = False, parkvec: bool = False,
              parkboth: bool = False) -> dict:
    ids = P.list_ids()
    if P.STOCK not in ids or not bare_loader():
        emit("load", {"ok": False, "ids": [f"{v:04x}:{p:04x}" for v, p in ids],
                      "interface_classes": camera_interface_classes(),
                      "note": "not a stock camera: unplug it for at least 30 s and plug it back in"})
        raise SystemExit(1)
    before = midi_ports()
    hexfile = OUT / "starter-ram.hex"
    src = (STARTER_PARKBOTH if parkboth else STARTER_PARKVEC if parkvec
           else STARTER_PARKSOF if parksof else STARTER_PARK if park else STARTER)
    hexfile.write_text(mkc2.to_ihx(mkc2.ram_image(src.read_text())))
    r = P.load_firmware(hexfile, loader=P.STOCK)
    gone = P.wait_gone(P.STOCK, 3)
    back = P.wait_for([P.STOCK], 10)
    ports = before
    t0 = time.monotonic()
    while time.monotonic() - t0 < 15:
        ports = midi_ports()
        if set(ports) - set(before):
            break
        time.sleep(0.5)
    new = sorted(set(ports) - set(before))
    res = {"ok": bool(back) and bool(new), "starter": src.name, "load": r, "left_bus_after_s": gone,
           "back_as_1618_0940": back, "midi_ports_before": before, "new_midi_ports": new,
           "macos_usb_view": usb_view()}
    emit("load", res)
    return res


def step_send(port: str | None = None) -> dict:
    import rtmidi
    fw = firmware_bytes()
    ports = midi_ports()
    if port is None:
        cands = [p for p in ports if "IAC" not in p and "Network" not in p]
        if len(cands) != 1:
            emit("send", {"ok": False, "ports": ports, "note": "pass --port: which one is the camera?"})
            raise SystemExit(1)
        port = cands[0]
    msgs = mkc2.midi_messages(fw)           # one pitch bend a byte, then the checked go
    out = rtmidi.MidiOut()
    out.open_port(ports.index(port))
    t0 = time.monotonic()
    for i, m in enumerate(msgs[:-1]):
        out.send_message(m)
        if i % 256 == 255:
            time.sleep(0.005)
    t_send = time.monotonic() - t0
    time.sleep(1.0)
    # No 0xA0 read of RAM here: nothing sends 0xA0 to a running program (hw rule, Dec 8).
    # `diag` shows what arrives.
    out.send_message(msgs[-1])
    up = P.wait_for([P.OPENPOLE], 10)
    del out
    res = {"ok": bool(up), "port": port, "bytes": len(fw), "messages": len(msgs),
           "go": bytes(msgs[-1]).hex(" "),
           "send_s": round(t_send, 3), "rate_bytes_per_s": round(len(fw) / t_send),
           "openpole_up_after_s": up and round(up[1], 2)}
    if up:
        time.sleep(0.5)
        cam = P.Camera(ids=(P.OPENPOLE,))
        d2 = cam.d2()
        cam.close()
        res.update({"d2_eeprom_10": d2["eeprom_10"], "d2_guid": d2["guid"], "usb_speed": d2["usb_speed"]})
    res["macos_usb_view"] = usb_view()
    emit("send", res)
    return res


def step_eeprom() -> dict:
    ids = P.list_ids()
    loaded = None
    if P.OPENPOLE not in ids:
        if P.STOCK not in ids or not bare_loader():
            emit("eeprom", {"ok": False, "interface_classes": camera_interface_classes(),
                            "note": "neither OpenPole nor a stock camera on the bus: unplug "
                                    "it for at least 30 s and plug it back in"})
            raise SystemExit(1)
        loaded = P.load_firmware(FIRMWARE, loader=P.STOCK)
        if not P.wait_for([P.OPENPOLE], 10):
            emit("eeprom", {"ok": False, "load": loaded, "note": "OpenPole did not come up"})
            raise SystemExit(1)
        time.sleep(0.5)
    cam = P.Camera(ids=(P.OPENPOLE,))
    full = b"".join(cam.eeprom(o, 64) for o in range(0, 256, 64))
    again = b"".join(cam.eeprom(o, 64) for o in range(0, 256, 64))
    across = cam.eeprom(0xF0, 32)              # reads past 0xFF
    d2 = cam.d2()
    cam.close()
    if full[0x80:] == full[:0x80]:
        size = "128 bytes (0x80-0xFF repeat 0x00-0x7F): too small for the starter"
    elif across[16:] == full[:16]:
        size = "256 bytes (a read past 0xFF wraps to 0x00)"
    else:
        size = "more than 256 bytes (a read past 0xFF does not wrap)"
    name = OUT / f"eeprom_full_{time.strftime('%Y%m%d-%H%M%S')}.bin"
    name.write_bytes(full)
    res = {"ok": full == again, "reads_agree": full == again, "size": size, "backup": str(name),
           "loaded_openpole_with_a0": loaded,
           "d2_matches_eeprom": d2["eeprom_10"] == full[0x10:0x12].hex() and d2["guid"] == full[0x18:0x28].hex(),
           "across_0xFF": across.hex(" "),
           "hex": [f"{i:02x}: {full[i:i + 16].hex(' ')}" for i in range(0, 256, 16)]}
    emit("eeprom", res)
    return res


def step_watch(seconds: float):
    """Print every change in the camera's USB ID, with times, for `seconds`; for 1618:0940
    also its interface classes (255: the chip's own loader, 1: the starter)."""
    last = None
    t0 = time.monotonic()
    seen = []
    while time.monotonic() - t0 < seconds:
        try:
            with P.usb1.USBContext() as c:      # fresh each time: macOS caches the list
                ids = sorted(f"{d.getVendorID():04x}:{d.getProductID():04x}"
                             for d in c.getDeviceIterator(skip_on_error=True)
                             if d.getVendorID() in (0x1618, 0x1718, 0x1209, 0x04B4))
            if "1618:0940" in ids:
                ids.append(f"classes {camera_interface_classes()}")
        except Exception as e:  # noqa: BLE001
            ids = [f"error: {e!r}"]
        if ids != last:
            seen.append((round(time.monotonic() - t0, 2), ids))
            print(f"{time.strftime('%H:%M:%S')} +{seen[-1][0]:7.2f} s  {ids or 'nothing'}", flush=True)
            last = ids
        time.sleep(0.1)
    emit("watch", {"changes": seen})


SPIN = bytes([0x80, 0xFE])       # sjmp . at 0x0000


def read_ram(h, top: int = 0x4000, chunk: int = 1024) -> bytes:
    """All of the FX2LP's 16 KB with 0xA0, in aligned blocks (see pmhw.load_firmware)."""
    return b"".join(bytes(h.controlRead(0xC0, 0xA0, s, 0, min(chunk, top - s), timeout=1000))
                    for s in range(0, top, chunk))


def step_spin(after: bool) -> dict:
    name = "spin-after" if after else "spin"
    if not bare_loader():
        emit(name, {"ok": False, "ids": [f"{v:04x}:{p:04x}" for v, p in P.list_ids()],
                    "interface_classes": camera_interface_classes(),
                    "note": "not the bare loader (vendor class): nothing sent"})
        raise SystemExit(1)
    with P.usb1.USBContext() as c:
        h = c.openByVendorIDAndProductID(*P.STOCK)
        h.controlWrite(0x40, 0xA0, P.CPUCS, 0, b"\x01", timeout=1000)   # CPU held in reset
        if after:
            ram = read_ram(h)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            (OUT / f"spin_after_{stamp}.bin").write_bytes(ram)
            befores = sorted(OUT.glob("spin_before_*.bin"))
            res = {"ok": True, "cpu": "held in reset (stock state)", "ram_head": ram[:16].hex(" "),
                   "loop_intact": ram[:2] == SPIN}
            if befores:
                old = befores[-1].read_bytes()
                diff = [a for a in range(len(ram)) if ram[a] != old[a]]
                res.update({"compared_with": befores[-1].name, "bytes_changed": len(diff),
                            "first_changed": [f"0x{a:04X}" for a in diff[:16]]})
            h.close()
            emit(name, res)
            return res
        h.controlWrite(0x40, 0xA0, 0x0000, 0, SPIN, timeout=1000)
        ram = read_ram(h)
        if ram[:2] != SPIN:
            h.close()
            emit(name, {"ok": False, "ram_head": ram[:16].hex(" "),
                        "note": "the loop did not read back: CPU left in reset"})
            raise SystemExit(1)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (OUT / f"spin_before_{stamp}.bin").write_bytes(ram)
        h.controlWrite(0x40, 0xA0, P.CPUCS, 0, b"\x00", timeout=1000)   # the CPU runs sjmp .
        released = time.strftime("%H:%M:%S")
        h.close()
    w = BusWatch()
    w.start()
    time.sleep(10)
    changes = w.stop()
    classes = camera_interface_classes()
    res = {"ok": len(changes) == 1 and bool(classes) and all(c == 255 for c in classes),
           "released_at": released, "bus_changes_10s": changes,
           "interface_classes": classes, "saved": f"spin_before_{stamp}.bin"}
    emit(name, res)
    return res


def step_probe(after: bool) -> dict:
    name = "probe-after" if after else "probe"
    if not bare_loader():
        emit(name, {"ok": False, "ids": [f"{v:04x}:{p:04x}" for v, p in P.list_ids()],
                    "interface_classes": camera_interface_classes(),
                    "note": "not the bare loader (vendor class): nothing sent"})
        raise SystemExit(1)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if after:
        with P.usb1.USBContext() as c:
            h = c.openByVendorIDAndProductID(*P.STOCK)
            h.controlWrite(0x40, 0xA0, P.CPUCS, 0, b"\x01", timeout=1000)   # CPU held in reset
            ram = read_ram(h)
            h.close()
        (OUT / f"probe_after_{stamp}.bin").write_bytes(ram)
        res = {"ok": True, "cpu": "held in reset (stock state)", "saved": f"probe_after_{stamp}.bin",
               **PR.decode(ram)}
        emit(name, res)
        return res
    r = P.load_firmware(PROBE, verify=True, loader=P.STOCK)
    t_release = time.monotonic()
    time.sleep(5.0)
    # 0xA0 reads while the CPU runs return what the 8051 is fetching, not RAM (seen on the
    # camera, 2026-12-10): hold the CPU in reset to read the status, then release it again,
    # and the probe starts over (it clears its RAM and counts again).
    with P.usb1.USBContext() as c:
        h = c.openByVendorIDAndProductID(*P.STOCK)
        h.controlWrite(0x40, 0xA0, P.CPUCS, 0, b"\x01", timeout=1000)
        held = time.monotonic() - t_release
        st = bytes(h.controlRead(0xC0, 0xA0, PR.ST, 0, 16, timeout=1000))
        tape = bytes(h.controlRead(0xC0, 0xA0, PR.TAPE, 0, 16, timeout=1000))
        h.controlWrite(0x40, 0xA0, P.CPUCS, 0, b"\x00", timeout=1000)
        h.close()
    status = {"magic": st[:4].decode("latin-1"), "sofs": int.from_bytes(st[4:8], "little"),
              "run": st[8], "active": st[9], "susps": st[10], "tape_head": tape.hex(" "),
              "ran_s": round(held, 2)}
    sof_rate = round(status["sofs"] / max(held - 0.15, 0.1))     # it clears RAM for ~0.1 s first
    w = BusWatch()
    w.start()
    time.sleep(8)
    changes = w.stop()
    classes = camera_interface_classes()
    res = {"ok": (status["magic"] == "PRB1" and 7000 <= sof_rate <= 9000
                  and status["active"] == 0 and status["run"] == PR.RUN0 and not any(tape)
                  and len(changes) == 1 and bool(classes) and all(c == 255 for c in classes)),
           "load": r, "status": status, "sofs_per_s": sof_rate, "bus_changes_8s": changes,
           "interface_classes": classes,
           "note": "ok: SOFs arrived (8000 a second at high speed) with no tape started; the "
                   "probe was released again and runs afresh: ready for one short unplug"}
    emit(name, res)
    return res


def step_check() -> dict:
    """What the camera is right now. stock: the chip's own loader, ready for 0xA0."""
    classes = camera_interface_classes()
    res = {"ids": [f"{v:04x}:{p:04x}" for v, p in P.list_ids()],
           "interface_classes": classes,
           "stock": bool(classes) and all(c == 255 for c in classes),
           "starter": bool(classes) and all(c == 1 for c in classes),
           "midi_ports": midi_ports(), "macos_usb_view": usb_view()}
    emit("check", res)
    return res


# --- the diagnostic starter -------------------------------------------------------------

class BusWatch(threading.Thread):
    """USB ID changes, with times, in the background (a fresh libusb context each look)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.t0 = time.monotonic()
        self.changes: list[tuple[float, list[str]]] = []
        self._stop_ev = threading.Event()

    def run(self):
        last = None
        while not self._stop_ev.is_set():
            try:
                with P.usb1.USBContext() as c:
                    ids = sorted(f"{d.getVendorID():04x}:{d.getProductID():04x}"
                                 for d in c.getDeviceIterator(skip_on_error=True)
                                 if d.getVendorID() in (0x1618, 0x1718, 0x1209, 0x04B4))
            except Exception as e:  # noqa: BLE001
                ids = [f"error: {e!r}"]
            if ids != last:
                self.changes.append((round(time.monotonic() - self.t0, 2), ids))
                last = ids
            time.sleep(0.1)

    def stop(self) -> list:
        self._stop_ev.set()
        self.join(2)
        return self.changes


def camera_interface_classes() -> list[int] | None:
    """Interface classes of the 1618:0940 device, all alternate settings: all 255 for the bare
    FX2 loader, [1, 1] (audio) for the starter or the diagnostic. None if it is not on the bus."""
    with P.usb1.USBContext() as c:
        for d in c.getDeviceIterator(skip_on_error=True):
            if (d.getVendorID(), d.getProductID()) == P.STOCK:
                return [s.getClass() for cfg in d.iterConfigurations()
                        for i in cfg.iterInterfaces() for s in i.iterSettings()][:4]
    return None


class DiagDevice:
    """The two vendor requests of the running diagnostic, reopening after a re-enumeration."""

    def __init__(self):
        self.ctx = None
        self.h = None

    def close(self):
        for x in (self.h, self.ctx):
            try:
                if x is not None:
                    x.close()
            except Exception:  # noqa: BLE001
                pass
        self.h = self.ctx = None

    def _open(self):
        self.close()
        self.ctx = P.usb1.USBContext()
        self.h = self.ctx.openByVendorIDAndProductID(*P.STOCK)
        if self.h is None:
            raise IOError("1618:0940 is not on the bus")

    def _retry(self, fn):
        err = None
        for _ in range(10):
            try:
                if self.h is None:
                    self._open()
                return fn(self.h)
            except Exception as e:  # noqa: BLE001
                err = e
                self.close()
                time.sleep(0.5)
        raise IOError(f"the diagnostic did not answer: {err!r}")

    def peek(self, addr: int, n: int) -> bytes:
        return bytes(self._retry(lambda h: h.controlRead(0xC0, D.PEEK, addr, 0, n, timeout=1000)))

    def mark(self, mode: int, flags: int):
        self._retry(lambda h: h.controlWrite(0x40, D.MARK, mode, flags, b"", timeout=1000))
        time.sleep(0.05)


def camera_port(before: list[str], timeout_s: float = 15) -> str | None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        new = sorted(set(midi_ports()) - set(before))
        if new:
            return new[0]
        time.sleep(0.5)
    return None


def step_diag(port: str | None, phases: list[str], idle_s: float) -> dict:
    import rtmidi
    ids = P.list_ids()
    classes = camera_interface_classes()
    if P.STOCK not in ids or not bare_loader():
        emit("diag", {"ok": False, "ids": [f"{v:04x}:{p:04x}" for v, p in ids],
                      "interface_classes": classes,
                      "note": "not a stock camera: unplug it for at least 30 s and plug it back in"})
        raise SystemExit(1)
    fw = firmware_bytes()
    watch = BusWatch()
    watch.start()
    before = midi_ports()
    ts = time.strftime("%Y%m%d-%H%M%S")
    full: dict = {"step": "starter-diag", "time": ts, "phases": phases, "idle_s": idle_s}
    res: dict = {}
    dev = DiagDevice()
    try:
        full["load"] = P.load_firmware(DIAG, loader=P.STOCK)
        full["left_bus_after_s"] = P.wait_gone(P.STOCK, 3)
        full["back_after_s"] = P.wait_for([P.STOCK], 10)
        port = port or camera_port(before)
        full["port"] = port
        full["midi_ports"] = midi_ports()
        full["interface_classes"] = camera_interface_classes()
        if port is None:
            raise RuntimeError("no new CoreMIDI port appeared for the camera")
        state = {"out": None}

        def send(messages):
            for attempt in range(2):
                try:
                    if state["out"] is None:
                        ports = midi_ports()
                        o = rtmidi.MidiOut()
                        o.open_port(ports.index(port))
                        state["out"] = o
                    for i, m in enumerate(messages):
                        state["out"].send_message(m)
                        if i % 256 == 255:
                            time.sleep(0.005)
                    return
                except Exception as e:  # noqa: BLE001
                    print(f"diag: MIDI send failed ({e!r}); reopening the port", flush=True)
                    state["out"] = None
                    time.sleep(1.0)
            raise RuntimeError("could not send to the camera's MIDI port")

        D.run(dev.peek, dev.mark, send, time.sleep, fw, phases=phases, idle_s=idle_s,
              note=lambda s: print(s, flush=True), res=res)
        full["ok"] = True
    except Exception as e:  # noqa: BLE001
        full["ok"] = False
        full["error"] = repr(e)
    finally:
        dev.close()
        full["bus_changes"] = watch.stop()
        full["macos_usb_view"] = usb_view()
    full.update(res)
    path = OUT / f"diag_{ts}.json"
    path.write_text(json.dumps(full, indent=1, default=str))
    short = {k: full[k] for k in ("ok", "error", "load", "left_bus_after_s", "back_after_s", "port",
                                  "midi_ports", "interface_classes") if k in full}
    short["record"] = str(path)
    if "snapshot" in res:
        short["snapshot"] = res["snapshot"]
        short["at_start"] = D.summary(res["at_start"])
    for ph in phases:
        if ph in res:
            sm = D.summary(res[ph])
            if "compare" in res[ph]:
                sm["compare"] = res[ph]["compare"]
                sm["after_go"] = res[ph]["after_go"]
            short[ph] = sm
    short["bus_changes"] = full["bus_changes"][:40]
    short["note"] = "the diagnostic is still running: unplug the camera for at least 30 s"
    emit("diag", short)
    return short


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["all", "load", "send", "eeprom", "watch", "check", "spin",
                                     "probe", "diag"])
    ap.add_argument("--after", action="store_true",
                    help="spin, probe: after the unplug, hold the CPU in reset and read RAM")
    ap.add_argument("--park", action="store_true",
                    help="load: the PARK = 1 starter (build/starter-park.ihx)")
    ap.add_argument("--parksof", action="store_true",
                    help="load: the PARKSOF = 1 starter (build/starter-parksof.ihx)")
    ap.add_argument("--parkvec", action="store_true",
                    help="load: the PARKVEC = 1 starter (build/starter-parkvec.ihx)")
    ap.add_argument("--parkboth", action="store_true",
                    help="load: PARKSOF and PARKVEC together (build/starter-parkboth.ihx)")
    ap.add_argument("--port", help="CoreMIDI destination name for 'send' and 'diag'")
    ap.add_argument("-s", "--seconds", type=float, default=60)
    ap.add_argument("--phases", default=",".join(D.PHASES),
                    help="diag: the phases to run, in order (default: all)")
    ap.add_argument("--idle", type=float, default=20, help="diag: seconds of the idle phase")
    a = ap.parse_args()
    if a.step in ("load", "all"):
        r = step_load(a.park, a.parksof, a.parkvec, a.parkboth)
        if not r["ok"] and a.step == "all":
            raise SystemExit(1)
    if a.step in ("send", "all"):
        step_send(a.port)
    if a.step in ("eeprom", "all"):
        step_eeprom()
    if a.step == "watch":
        step_watch(a.seconds)
    if a.step == "check":
        step_check()
    if a.step == "spin":
        step_spin(a.after)
    if a.step == "probe":
        step_probe(a.after)
    if a.step == "diag":
        step_diag(a.port, [p for p in a.phases.split(",") if p], a.idle)


if __name__ == "__main__":
    main()
