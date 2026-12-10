"""Try the MIDI starter (starter/README.md) on a real PoleMaster without writing its EEPROM.

    python hw/starter_try.py all        # everything below, in order
    python hw/starter_try.py load       # starter into RAM with 0xA0; it comes back as MIDI
    python hw/starter_try.py send       # OpenPole over CoreMIDI, then the go message
    python hw/starter_try.py eeprom     # full EEPROM backup and size check, through OpenPole
    python hw/starter_try.py watch -s 120   # print USB ID changes (for unplug tests)

The starter goes into RAM only, behind a shim that does what a C2 boot would (RENUM=1,
reconnect): see `mkc2.py --ram-hex`. The EEPROM is only read, with OpenPole's CA
request. Nothing here sends CB or B4 (pmhw refuses them anyway).

Needs what pmhw needs, plus python-rtmidi for CoreMIDI (`pip install python-rtmidi`),
build/openpole.hex and build/starter.ihx (`make` and `make starter`).
Each step prints JSON and appends it to hw/recordings/results.jsonl.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "starter"))
import pmhw as P  # noqa: E402
import mkc2  # noqa: E402

OUT = HERE / "recordings"
OUT.mkdir(exist_ok=True)
FIRMWARE = ROOT / "build" / "openpole.hex"
STARTER = ROOT / "build" / "starter.ihx"
GO = [0x90, 0x3C, 0x7F]          # any message that is not a channel-1 pitch bend


def emit(step: str, result: dict):
    result = {"step": "starter-" + step, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), **result}
    print(json.dumps(result, indent=1, default=str), flush=True)
    with open(OUT / "results.jsonl", "a") as f:
        f.write(json.dumps(result, default=str) + "\n")


def midi_ports() -> list[str]:
    import rtmidi
    m = rtmidi.MidiOut()          # a new client each time: CoreMIDI's list is then current
    try:
        return m.get_ports()
    finally:
        del m


def usb_view() -> str:
    """macOS's own view of the camera (interfaces and classes)."""
    try:
        out = subprocess.run(["system_profiler", "SPUSBDataType"], capture_output=True,
                             text=True, timeout=30).stdout
    except Exception as e:  # noqa: BLE001
        return f"system_profiler failed: {e}"
    lines = out.splitlines()
    for i, l in enumerate(lines):
        if "0x1618" in l or "0x1209" in l:
            return "\n".join(lines[max(0, i - 4):i + 12])
    return "camera not in system_profiler output"


def firmware_bytes(path=FIRMWARE) -> bytes:
    d = {k: v for k, v in P.IntelHex(str(path)).todict().items() if isinstance(k, int)}
    top = max(d) + 1
    if top > 0x3E00:
        raise SystemExit("firmware reaches 0x%04X: it would overwrite the starter" % top)
    return bytes(d.get(a, 0) for a in range(top))


def step_load() -> dict:
    ids = P.list_ids()
    if P.STOCK not in ids:
        emit("load", {"ok": False, "ids": [f"{v:04x}:{p:04x}" for v, p in ids],
                      "note": "no 1618:0940: unplug the camera for a minute and plug it back in"})
        raise SystemExit(1)
    before = midi_ports()
    hexfile = OUT / "starter-ram.hex"
    hexfile.write_text(mkc2.to_ihx(mkc2.ram_image(STARTER.read_text())))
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
    res = {"ok": bool(back) and bool(new), "load": r, "left_bus_after_s": gone,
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
    out = rtmidi.MidiOut()
    out.open_port(ports.index(port))
    t0 = time.monotonic()
    for i, v in enumerate(fw):
        out.send_message([0xE0, v & 0x7F, v >> 7])
        if i % 256 == 255:
            time.sleep(0.005)
    t_send = time.monotonic() - t0
    time.sleep(1.0)
    # The FX2 core answers 0xA0 reads whatever the firmware does: check RAM before starting it.
    verify = {}
    try:
        with P.usb1.USBContext() as c:         # fresh: the device re-enumerated since load
            h = c.openByVendorIDAndProductID(*P.STOCK)
            got = b""
            for s in range(0, len(fw), 1024):
                got += bytes(h.controlRead(0xC0, 0xA0, s, 0, min(1024, len(fw) - s), timeout=1000))
            h.close()
        bad = [a for a in range(len(fw)) if got[a] != fw[a]]
        verify = {"ram_matches": not bad, "mismatches": len(bad), "first_bad": [hex(a) for a in bad[:8]]}
    except Exception as e:  # noqa: BLE001
        verify = {"ram_read_error": repr(e)}
    out.send_message(GO)
    t_go = time.monotonic()
    up = P.wait_for([P.OPENPOLE], 10)
    del out
    res = {"ok": bool(up), "port": port, "bytes": len(fw), "messages": len(fw) + 1,
           "send_s": round(t_send, 3), "rate_bytes_per_s": round(len(fw) / t_send),
           **verify, "openpole_up_after_s": up and round(up[1], 2)}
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
        if P.STOCK not in ids:
            emit("eeprom", {"ok": False, "note": "neither OpenPole nor 1618:0940 on the bus"})
            raise SystemExit(1)
        loaded = P.load_firmware(FIRMWARE, loader=P.STOCK)   # works over the starter too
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
    """Print every change in the camera's USB ID, with times, for `seconds`."""
    last = None
    t0 = time.monotonic()
    seen = []
    while time.monotonic() - t0 < seconds:
        with P.usb1.USBContext() as c:          # fresh each time: macOS caches the list
            ids = sorted(f"{d.getVendorID():04x}:{d.getProductID():04x}"
                         for d in c.getDeviceIterator(skip_on_error=True)
                         if d.getVendorID() in (0x1618, 0x1718, 0x1209, 0x04B4))
        if ids != last:
            seen.append((round(time.monotonic() - t0, 2), ids))
            print(f"{time.strftime('%H:%M:%S')} +{seen[-1][0]:7.2f} s  {ids or 'nothing'}", flush=True)
            last = ids
        time.sleep(0.1)
    emit("watch", {"changes": seen})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["all", "load", "send", "eeprom", "watch"])
    ap.add_argument("--port", help="CoreMIDI destination name for 'send'")
    ap.add_argument("-s", "--seconds", type=float, default=60)
    a = ap.parse_args()
    if a.step in ("load", "all"):
        r = step_load()
        if not r["ok"] and a.step == "all":
            raise SystemExit(1)
    if a.step in ("send", "all"):
        step_send(a.port)
    if a.step in ("eeprom", "all"):
        step_eeprom()
    if a.step == "watch":
        step_watch(a.seconds)


if __name__ == "__main__":
    main()
