"""Try the PTP test firmware (ptp/README.md) on a real PoleMaster from a Mac.

    python hw/ptp_try.py load           # ptptest into RAM with 0xA0; it comes back as a PTP camera
    python hw/ptp_try.py time -n 10     # ImageCaptureCore: open a session, time 10 full frames
    python hw/ptp_try.py all            # both

`load` needs a stock camera (unplugged for 30 s or more, back as 1618:0940 with the bare
loader's vendor-class interfaces) and sends 0xA0 to nothing else. Nothing here writes the
EEPROM. `time` builds hw/ptp_try.swift with swiftc (the Command Line Tools are enough) and
runs it; its JSON lines go to hw/recordings/ptp_<time>.jsonl, and a summary to
hw/recordings/results.jsonl. Afterwards the camera keeps running the test firmware until it
is unplugged for 30 s.

Needs what pmhw needs, and build/ptptest.hex (`make ptptest`).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import pmhw as P  # noqa: E402

OUT = HERE / "recordings"
OUT.mkdir(exist_ok=True)
FIRMWARE = ROOT / "build" / "ptptest.hex"
SWIFT_SRC = HERE / "ptp_try.swift"
SWIFT_BIN = ROOT / "build" / "ptp_try"
PTPTEST = (0x1209, 0x0001)


def emit(step: str, result: dict):
    result = {"step": "ptp-" + step, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), **result}
    print(json.dumps(result, indent=1, default=str), flush=True)
    with open(OUT / "results.jsonl", "a") as f:
        f.write(json.dumps(result, default=str) + "\n")


def interface_classes(vid_pid) -> list[int] | None:
    with P.usb1.USBContext() as c:
        for d in c.getDeviceIterator(skip_on_error=True):
            if (d.getVendorID(), d.getProductID()) == vid_pid:
                return [s.getClass() for cfg in d.iterConfigurations()
                        for i in cfg.iterInterfaces() for s in i.iterSettings()][:4]
    return None


def step_load() -> dict:
    classes = interface_classes(P.STOCK)
    if not classes or not all(c == 255 for c in classes):
        emit("load", {"ok": False, "ids": [f"{v:04x}:{p:04x}" for v, p in P.list_ids()],
                      "stock_interface_classes": classes,
                      "note": "not a stock camera: unplug it for at least 30 s and plug it back in"})
        raise SystemExit(1)
    r = P.load_firmware(FIRMWARE, loader=P.STOCK)
    r.pop("released_at", None)
    up = P.wait_for([PTPTEST], 10)
    time.sleep(0.5)
    classes = interface_classes(PTPTEST)
    res = {"ok": bool(up) and classes == [6], "load": r, "up_after_s": up and round(up[1], 2),
           "interface_classes": classes}
    emit("load", res)
    return res


def build_tool():
    if SWIFT_BIN.exists() and SWIFT_BIN.stat().st_mtime >= SWIFT_SRC.stat().st_mtime:
        return
    SWIFT_BIN.parent.mkdir(exist_ok=True)
    r = subprocess.run(["swiftc", "-O", "-swift-version", "5", str(SWIFT_SRC), "-o", str(SWIFT_BIN)],
                       capture_output=True, text=True)
    if r.returncode:
        emit("build", {"ok": False, "stderr": r.stderr[-4000:]})
        raise SystemExit(1)


def step_time(frames: int) -> dict:
    build_tool()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    log = OUT / f"ptp_{stamp}.jsonl"
    lines = []
    with open(log, "w") as f:
        p = subprocess.Popen([str(SWIFT_BIN), str(frames)], stdout=subprocess.PIPE, text=True,
                             env={**os.environ})
        try:
            for line in p.stdout:
                print(line, end="", flush=True)
                f.write(line)
                try:
                    lines.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
            p.wait(timeout=600)
        except subprocess.TimeoutExpired:
            p.kill()
    by = {}
    for x in lines:
        by.setdefault(x.get("step"), []).append(x)
    res = {"ok": p.returncode == 0, "exit": p.returncode, "record": log.name,
           "device_info": (by.get("device_info") or [None])[0],
           "frames": (by.get("frames") or [None])[0],
           "frame_errors": sum(1 for x in by.get("test_frame", [])
                               if x.get("counter_errors") or x.get("response") != 0x2001),
           "log": (by.get("log") or [{}])[0].get("entries")}
    emit("time", res)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["all", "load", "time"])
    ap.add_argument("-n", "--frames", type=int, default=10)
    a = ap.parse_args()
    if a.step in ("load", "all"):
        r = step_load()
        if not r["ok"]:
            raise SystemExit(1)
        if a.step == "all":
            time.sleep(2)
    if a.step in ("time", "all"):
        step_time(a.frames)


if __name__ == "__main__":
    main()
