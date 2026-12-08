"""Hardware checks against the behavior spec, run step by step on a real PoleMaster.

    python hw/checks.py load build/openpole.hex
    python hw/checks.py info
    python hw/checks.py stream
    ...

Each step prints a JSON result and appends it to hw/recordings/results.jsonl.
Recordings (frames) go to hw/recordings/, which git ignores.
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pmhw as P  # noqa: E402

OUT = Path(__file__).resolve().parent / "recordings"
OUT.mkdir(exist_ok=True)
SENSOR_REGS = [0x3000, 0x3002, 0x3004, 0x3006, 0x3008, 0x300A, 0x300C, 0x3012, 0x301A, 0x301E,
               0x30B0, 0x3EE4, 0x3056, 0x3058, 0x305A, 0x305C, 0x30D4, 0x3088, 0x302E, 0x3030]


def emit(step: str, result: dict):
    result = {"step": step, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), **result}
    print(json.dumps(result, indent=1, default=str))
    with open(OUT / "results.jsonl", "a") as f:
        f.write(json.dumps(result, default=str) + "\n")


def regs(cam) -> dict:
    out = {}
    for r in SENSOR_REGS:
        try:
            out[f"{r:04X}"] = f"{cam.reg(r):04X}"
        except Exception as e:  # noqa: BLE001
            out[f"{r:04X}"] = f"err {e}"
    return out


def frame_stats(frames, chunks=None) -> dict:
    full = [f for f in frames if f.complete]
    iv = [b.start_t - a.start_t for a, b in zip(frames, frames[1:])]
    out = {
        "frames": len(frames), "complete": len(full),
        "sizes": [len(f.data) for f in frames][:12],
        "marker_byte5": sorted({f.marker[4] for f in frames}),
        "interval_ms_median": round(st.median(iv) * 1000, 1) if iv else None,
        "interval_ms_minmax": [round(min(iv) * 1000, 1), round(max(iv) * 1000, 1)] if iv else None,
    }
    if full:
        a = np.frombuffer(full[-1].data, np.uint8).reshape(960, 1280)
        out.update(mean=round(float(a.mean()), 2), std=round(float(a.std()), 2),
                   p99=int(np.percentile(a, 99)), max=int(a.max()), min=int(a.min()),
                   saturated_frac=round(float((a == 255).mean()), 5))
    return out


def capture(cam, seconds: float) -> tuple[list, dict]:
    s = cam.stream
    m = s.mark()
    time.sleep(seconds)
    frames, extra = P.split_frames(s.take(m))
    return frames, extra


# --- steps ----------------------------------------------------------------------

def step_ids(a):
    emit("ids", {"devices": [f"{v:04x}:{p:04x}" for v, p in P.list_ids()]})


def step_load(a):
    before = P.list_ids()
    assert P.STOCK in before, "camera is not at the stock loader (1618:0940); unplug and replug it"
    info = P.load_firmware(a.hex)
    t_rel = info.pop("released_at")
    gone = P.wait_gone(P.STOCK, 5)
    print("If macOS asks to allow the accessory, click Allow.", flush=True)
    found = P.wait_for([P.OPENPOLE, P.QHY], a.wait)
    info.update(stock_gone_after_s=None if gone is None else round(gone, 3),
                new_id=None if not found else f"{found[0][0]:04x}:{found[0][1]:04x}",
                reenumerated_after_s=None if not found else round(time.monotonic() - t_rel, 3),
                firmware=str(a.hex))
    emit("load", info)


def step_info(a):
    cam = P.Camera()
    dev = cam.dev
    h = cam.h
    def s(i):
        try:
            return h.getStringDescriptor(i, 0x0409) if i else None
        except Exception as e:  # noqa: BLE001
            return f"err {e}"
    raw_dev = bytes(h.controlRead(0x80, 6, 0x0100, 0, 18))
    raw_cfg = bytes(h.controlRead(0x80, 6, 0x0200, 0, 255))
    try:
        raw_other = bytes(h.controlRead(0x80, 6, 0x0700, 0, 255)).hex()
    except Exception as e:  # noqa: BLE001
        raw_other = f"err {e}"
    try:
        raw_qual = bytes(h.controlRead(0x80, 6, 0x0600, 0, 10)).hex()
    except Exception as e:  # noqa: BLE001
        raw_qual = f"err {e}"
    res = {"id": f"{cam.id[0]:04x}:{cam.id[1]:04x}", "speed": dev.getDeviceSpeed(),
           "manufacturer": s(raw_dev[14]), "product": s(raw_dev[15]),
           "device_desc": raw_dev.hex(), "config_desc": raw_cfg.hex(),
           "other_speed_desc": raw_other, "qualifier_desc": raw_qual}
    for name, fn in [] if a.skip_d else [("d2", cam.d2), ("d3", cam.d3)]:
        try:
            res[name] = fn()
        except Exception as e:  # noqa: BLE001
            res[name] = f"err {e}"
    try:
        res["c2"] = cam.vin(0xC2, length=10).hex()
    except Exception as e:  # noqa: BLE001
        res["c2"] = f"err {e}"
    try:
        res["eeprom_0_40"] = cam.eeprom(0, 0x40).hex()
    except Exception as e:  # noqa: BLE001
        res["eeprom_0_40"] = f"err {e}"
    res["sensor_regs"] = regs(cam)
    cam.close()
    emit("info", res)


def step_init(a):
    """A0 mode 0 as the app sends it; then registers and status."""
    cam = P.Camera()
    t0 = time.monotonic()
    cam.init(a.mode)
    t_ctrl = time.monotonic() - t0
    time.sleep(0.3)
    emit("init", {"mode": a.mode, "a0_request_s": round(t_ctrl, 3), "d2": cam.d2(), "d3": cam.d3(),
                  "sensor_regs": regs(cam)})
    cam.close()


def step_stream(a):
    """The app's connect sequence (A0 0, A6 00), then frames: size, rate, marker, first frame."""
    cam = P.Camera()
    s = cam.start_stream()
    t0 = time.monotonic()
    cam.init(0)
    t_a0 = time.monotonic()
    after_a0, _ = P.split_frames(s.take())
    pre = s.take()
    time.sleep(0.3)
    m = s.mark()
    cam.a6(0x00)
    t_a6 = time.monotonic()
    time.sleep(a.seconds)
    allc = s.take()
    frames, extra = P.split_frames(allc[m:])
    before_a6 = allc[:m]
    first_marker = next((c.t for c in allc[m:] if len(c.data) % 512 == 5), None)
    res = {"a0_request_s": round(t_a0 - t0, 3),
           "bytes_before_a6": sum(len(c.data) for c in before_a6),
           "markers_before_a6": sum(1 for c in before_a6 if len(c.data) % 512 == 5),
           "first_marker_after_a6_ms": None if first_marker is None else round((first_marker - t_a6) * 1000, 1),
           "usb_errors": s.errors, **extra, **frame_stats(frames)}
    cam.stop_stream()
    if a.save and any(f.complete for f in frames):
        np.save(OUT / "stream_last.npy", np.frombuffer([f for f in frames if f.complete][-1].data, np.uint8).reshape(960, 1280))
    cam.close()
    emit("stream", res)


def step_b3(a):
    """Desktop start on a freshly loaded firmware: BB writes of the A0 sequence's sensor
    writes, then B3. The spec expects a marker at once and a partial first frame
    (about 920 KB on the bench), then full frames. Must run before any D1 A0."""
    import csv
    cam = P.Camera()
    rows = list(csv.DictReader(open(Path(__file__).resolve().parent.parent / "data" / "init_sequence.csv")))
    # A "read-modify" row means the next write to that register ORs its value into what
    # the sensor holds (0x30B0, 0x3EE4). Writing the value as is clears the PLL bypass bit
    # of 0x30B0: on hardware the sensor then runs its PLL at ~176 MHz, far past the
    # FX2's 48 MHz IFCLK limit, and nothing reaches the FIFO (2026-12-08).
    rmw = set()
    for r in rows:
        reg = int(r["register"], 16) if r["kind"] in ("write", "read-modify") else None
        if r["kind"] == "read-modify":
            rmw.add(reg)
        elif r["kind"] == "write":
            v = int(r["value"], 16)
            if reg in rmw:
                v |= cam.reg(reg)
                rmw.discard(reg)
            cam.vout(0xBB, 0, reg, P.be(v, 2))
    time.sleep(0.4)
    s = cam.start_stream()
    time.sleep(0.3)
    pre = s.take()
    m = s.mark()
    t0 = time.monotonic()
    cam.vout(0xB3)
    time.sleep(a.seconds)
    ch = s.take(m)
    frames, extra = P.split_frames(ch)
    first = next((c.t for c in ch if len(c.data) % 512 == 5), None)
    cam.stop_stream()
    cam.close()
    full = [f for f in frames if f.complete]
    if a.save and full:
        np.save(OUT / f"b3_{time.strftime('%Y%m%d-%H%M%S')}.npy",
                np.frombuffer(full[-1].data, np.uint8).reshape(960, 1280))
    emit("b3", {"bytes_before_b3": sum(len(c.data) for c in pre),
                "first_marker_after_b3_ms": None if first is None else round((first - t0) * 1000, 1),
                **extra, **frame_stats(frames)})


def step_exposure(a):
    """A3 sweep: 0x3012, D3, frame interval and brightness against the spec's table."""
    cam = P.Camera()
    cam.init(0)
    time.sleep(0.3)
    if a.gain is not None:
        cam.gain(a.analog, a.gain)
    s = cam.start_stream()
    cam.a6(0x00)
    rows = []
    for us in a.us:
        cam.exposure(us)
        time.sleep(0.05)
        frame_ms = max(0.13, us / 1e6) * 1000
        settle = max(0.4, 3 * frame_ms / 1000)
        time.sleep(settle)
        frames, extra = capture(cam, max(1.0, a.frames * frame_ms / 1000))
        d3 = cam.d3()
        rows.append({"us": us, "reg_3012": cam.reg(0x3012), "spec_3012": max(1, min(65000, (us // 3150) * 24)),
                     "d3_effective_us": d3["effective_us"], "d2_exposure_us": cam.d2()["exposure_us"],
                     **frame_stats(frames)})
        print(json.dumps(rows[-1]), flush=True)
    cam.stop_stream()
    cam.close()
    emit("exposure", {"analog": a.analog, "gain": a.gain, "rows": rows})


def step_gain(a):
    """A4 sweep: register values (read-modify-write keeps other bits) and brightness."""
    cam = P.Camera()
    cam.init(0)
    time.sleep(0.3)
    s = cam.start_stream()
    cam.a6(0x00)
    cam.exposure(a.exp)
    time.sleep(0.5)
    rows = []
    for analog in a.analog:
        for dg in a.digital:
            cam.gain(analog, dg)
            time.sleep(0.5)
            frames, _ = capture(cam, 0.8)
            rows.append({"analog": analog, "digital": dg, "30B0": f"{cam.reg(0x30B0):04X}",
                         "3EE4": f"{cam.reg(0x3EE4):04X}", "3056": f"{cam.reg(0x3056):04X}",
                         "305A": f"{cam.reg(0x305A):04X}", **frame_stats(frames)})
            print(json.dumps(rows[-1]), flush=True)
    cam.stop_stream()
    cam.close()
    emit("gain", {"exposure_us": a.exp, "rows": rows})


def step_long(a):
    """Long exposure through D1 A3 (clock freeze): marker interval, D2 countdown,
    frames after the freeze."""
    cam = P.Camera()
    cam.init(0)
    time.sleep(0.3)
    s = cam.start_stream()
    cam.a6(0x00)
    time.sleep(0.5)
    m = s.mark()
    t0 = time.monotonic()
    cam.exposure(a.us)
    d2_log = []
    t_end = t0 + a.cycles * (a.us / 1e6) * (4 if a.qhy else 1.3) + 3
    while time.monotonic() < t_end:
        d2 = cam.d2()
        d2_log.append((round(time.monotonic() - t0, 2), d2["remaining_us"]))
        time.sleep(0.25)
        ch = s.take(m)
        if sum(1 for c in ch if len(c.data) % 512 == 5) >= a.cycles + 1:
            break
    ch = s.take(m)
    frames, extra = P.split_frames(ch)
    markers = [round(c.t - t0, 3) for c in ch if len(c.data) % 512 == 5]
    d3 = cam.d3()
    if a.save and any(f.complete for f in frames):
        w = P.SessionWriter(OUT / f"long_{a.us // 1000}ms.pfsess")
        for f in frames:
            if f.complete:
                w.frame(f.data, a.us, 0)
        w.close()
    cam.exposure(20000)
    cam.stop_stream()
    cam.close()
    # the countdown: first nonzero reading and how fast it falls
    nz = [x for x in d2_log if x[1]]
    rate = None
    if len(nz) >= 2:
        (t1, r1), (t2, r2) = nz[0], nz[-1]
        if t2 > t1:
            rate = round((r1 - r2) / 1000 / (t2 - t1), 3)  # spec: ticks per second / 1000 = 1.0
    emit("long", {"us": a.us, "markers_s": markers,
                  "marker_intervals_s": [round(b - a_, 3) for a_, b in zip(markers, markers[1:])],
                  "d2_ticks_per_ms_of_wallclock": rate, "d2_samples": d2_log[:6] + d2_log[-3:],
                  "d3": d3, **extra, **frame_stats(frames)})


def step_record(a):
    """Record frames to a PoleFaster session file (and the last one as .npy)."""
    cam = P.Camera()
    cam.init(0)
    time.sleep(0.3)
    cam.gain(a.analog, a.gain)
    s = cam.start_stream()
    cam.a6(0x00)
    cam.exposure(a.exp)
    time.sleep(max(0.5, 2.5 * a.exp / 1e6))
    m = s.mark()
    path = OUT / f"{a.name}.pfsess"
    w = P.SessionWriter(path)
    w.log(f"pmhw record exp={a.exp}us analog={a.analog} digital={a.gain} firmware_id={cam.id}")
    n = 0
    last = None
    t_end = time.monotonic() + a.seconds
    while time.monotonic() < t_end and n < a.max_frames:
        time.sleep(0.2)
        frames, _ = P.split_frames(s.take(m))
        for f in frames[n:]:
            if f.complete:
                w.frame(f.data, a.exp, a.gain)
                last = f
        n = len(frames)
    w.close()
    cam.stop_stream()
    cam.close()
    if last:
        np.save(OUT / f"{a.name}_last.npy", np.frombuffer(last.data, np.uint8).reshape(960, 1280))
    emit("record", {"file": str(path), "frames_written": w.seq, "exposure_us": a.exp,
                    **frame_stats([last] if last else [])})


def step_stock(a):
    """Back to stock by power: the user unplugs, waits, and replugs. Sends nothing.
    (0xA0 to running firmware halts the CPU; see INCIDENT-2026-12-08.md.)"""
    known = [P.STOCK, P.CYPRESS, P.QHY, P.OPENPOLE]
    present = [vp for vp in P.list_ids() if vp in known]
    print("Unplug the camera now, then plug it back in.", flush=True)
    t0 = time.monotonic()
    gone = P.wait_gone(present[0], 600) if present else 0.0
    t_gone = time.monotonic()
    back = P.wait_for([P.STOCK], a.timeout)
    emit("stock", {"before": [f"{v:04x}:{p:04x}" for v, p in present],
                   "unplugged_after_s": None if gone is None else round(gone, 1),
                   "stock_back": bool(back),
                   "unplugged_for_s": round(time.monotonic() - t_gone, 1) if back else None,
                   "waited_s": round(time.monotonic() - t0, 1)})


DBG_FIELDS = ["EP2CS", "EP2FIFOFLGS", "EP24FIFOFLGS", "EP2468STAT", "EP2FIFOBCH", "EP2FIFOBCL",
              "EP2BCH", "EP2BCL", "IFCONFIG", "EP2CFG", "EP2FIFOCFG", "REVCTL", "FIFOPINPOLAR",
              "PORTACFG", "TCON", "IE", "IOA", "CPUCS", "USBCS", "INTSETUP", "EP4CFG", "EP6CFG",
              "EP8CFG", "OEA", "EP2AUTOINLENH", "EP2AUTOINLENL", "PINFLAGSAB", "PINFLAGSCD"]


def read_dbg(cam) -> dict:
    """OpenPole debug builds only (make debug): request 0xE0, read only."""
    d = bytes(cam.vin(0xE0, length=32))
    out = {"int0": int.from_bytes(d[0:2], "big"), "markers": int.from_bytes(d[2:4], "big")}
    out.update({k: f"{v:02X}" for k, v in zip(DBG_FIELDS, d[4:])})
    return out


def step_dbg(a):
    cam = P.Camera()
    assert cam.id == P.OPENPOLE, "0xE0 exists only in OpenPole debug builds"
    emit("dbg", read_dbg(cam))
    cam.close()


def app_gain(cam, digital: int):
    """A4 exactly as PoleFaster sends it: analog 2, then the digital gain, for each channel."""
    return cam.d1(0xA4, 0, 2, digital >> 8, digital & 0xFF, 0, 2, digital >> 8, digital & 0xFF,
                  0, 2, digital >> 8, digital & 0xFF)


def app_connect(cam, exposure_us: int, gain: int, a0: bool = True) -> dict:
    """PoleFaster's openStream: reads queued first, D1 A0 0, 500 ms, A3, A4, A6 00, then D2.
    With a0=False, a reconnect that leaves the running sensor as it is: A3, A4, A6 00."""
    s = cam.start_stream()
    if a0:
        cam.init(0)
        time.sleep(0.5)
    cam.exposure(exposure_us)
    app_gain(cam, gain)
    cam.a6(0x00)
    d2 = cam.d2()
    return {"d2_exposure_us": d2["exposure_us"], "usb_speed": d2["usb_speed"],
            "sensor_ready": d2["sensor_ready"], "stream": s}


def frames_for(cam, seconds: float) -> dict:
    s = cam.stream
    m = s.mark()
    time.sleep(seconds)
    chunks = s.take(m)
    frames, extra = P.split_frames(chunks)
    full = [f for f in frames if f.complete]
    return {"markers": sum(1 for c in chunks if len(c.data) % 512 == 5),
            "bytes": sum(len(c.data) for c in chunks),
            "frames": len(frames), "complete": len(full), "usb_errors": cam.stream.errors,
            "mean": round(float(np.frombuffer(full[-1].data, np.uint8).mean()), 2) if full else None}


def step_phone(a):
    """Replays the PoleFaster session that preceded the second outage, one phase per run.
    Debug build only, so each phase can read the frame-path counters (0xE0, read only).

    start:  connect as the app does, then the auto-exposure steps 1 → 1.6 → 2.6 → 4 s,
            then leave as the app did: cancel the reads and close, sensor still streaming.
    check:  read only: D2 and 0xE0, to see whether the firmware still answers.
    reopen: the app's reconnect: the whole connect sequence again at 4 s."""
    cam = P.Camera()
    qhy = cam.id == P.QHY       # QHY's firmware: same requests, no 0xE0 counters
    dbg = (lambda c: {"int0": None, "markers": None}) if qhy else read_dbg
    res = {"phase": a.phase, "firmware": "qhy" if qhy else "openpole"}
    t0 = time.monotonic()
    try:
        res["dbg_before"] = dbg(cam)
        res["sensor_ready_before"] = cam.d2()["sensor_ready"]   # D2 byte 34 (0 on QHY's)
        if a.phase == "start":
            c = app_connect(cam, 1_000_000, 50)
            c.pop("stream")
            res["connect"] = c
            res["at_1000ms"] = frames_for(cam, 3.0)
            for ms in (1600, 2560, 4000):
                cam.exposure(ms * 1000)
                app_gain(cam, 50)
                res[f"at_{ms}ms"] = frames_for(cam, 2.2 * ms / 1000 + 0.5)
            res["dbg_streaming"] = dbg(cam)
            if a.regs:
                dump = {f"{r:04X}": cam.reg(r) for base, end in ((0x3000, 0x3100), (0x3100, 0x3200), (0x3E00, 0x3F00))
                        for r in range(base, end, 2)}
                Path(a.regs).write_text(json.dumps({"time": time.strftime("%H:%M:%S"), "regs": dump}))
                res["regs_saved"] = a.regs
        elif a.phase == "reopen":
            c = app_connect(cam, a.exp, 50, a0=not a.no_a0)
            res["a0_sent"] = not a.no_a0
            c.pop("stream")
            res["connect"] = c
            for i in range(a.checks):
                res[f"after_{(i + 1) * a.every:.0f}s"] = {**frames_for(cam, a.every), "dbg": dbg(cam)}
        else:
            res["d2"] = {k: v for k, v in cam.d2().items() if k != "raw"}
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"
    finally:
        res["seconds"] = round(time.monotonic() - t0, 1)
        try:
            cam.close()   # leaving: cancel reads, release, close; nothing sent
        except Exception as e:  # noqa: BLE001
            res["close_error"] = str(e)
    res["ids_after"] = [f"{v:04x}:{p:04x}" for v, p in P.list_ids()]
    emit("phone", res)


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="step", required=True)
    sp.add_parser("ids").set_defaults(fn=step_ids)
    sp.add_parser("dbg").set_defaults(fn=step_dbg)
    p = sp.add_parser("load"); p.add_argument("hex"); p.add_argument("--wait", type=float, default=90); p.set_defaults(fn=step_load)
    p = sp.add_parser("info"); p.add_argument("--skip-d", action="store_true", help="no D2/D3 (QHY's 2015 build has none)"); p.set_defaults(fn=step_info)
    p = sp.add_parser("init"); p.add_argument("--mode", type=int, default=0); p.set_defaults(fn=step_init)
    p = sp.add_parser("stream"); p.add_argument("--seconds", type=float, default=5); p.add_argument("--save", action="store_true"); p.set_defaults(fn=step_stream)
    p = sp.add_parser("b3"); p.add_argument("--seconds", type=float, default=1.5); p.add_argument("--save", action="store_true"); p.set_defaults(fn=step_b3)
    p = sp.add_parser("exposure"); p.add_argument("--us", type=int, nargs="+", default=[1000, 10000, 100000, 1000000, 5000000])
    p.add_argument("--frames", type=int, default=4); p.add_argument("--analog", type=int, default=2); p.add_argument("--gain", type=int)
    p.set_defaults(fn=step_exposure)
    p = sp.add_parser("gain"); p.add_argument("--exp", type=int, default=100000)
    p.add_argument("--analog", type=int, nargs="+", default=[0, 2, 4, 8, 15]); p.add_argument("--digital", type=int, nargs="+", default=[0x20, 0x40, 0xFF])
    p.set_defaults(fn=step_gain)
    p = sp.add_parser("long"); p.add_argument("--us", type=int, default=12_000_000); p.add_argument("--cycles", type=int, default=2)
    p.add_argument("--qhy", action="store_true"); p.add_argument("--save", action="store_true"); p.set_defaults(fn=step_long)
    p = sp.add_parser("record"); p.add_argument("name"); p.add_argument("--exp", type=int, default=1_000_000)
    p.add_argument("--analog", type=int, default=2); p.add_argument("--gain", type=int, default=0x40)
    p.add_argument("--seconds", type=float, default=20); p.add_argument("--max-frames", type=int, default=50); p.set_defaults(fn=step_record)
    p = sp.add_parser("stock"); p.add_argument("--timeout", type=float, default=600); p.set_defaults(fn=step_stock)
    p = sp.add_parser("phone"); p.add_argument("phase", choices=["start", "check", "reopen"])
    p.add_argument("--exp", type=int, default=4_000_000); p.add_argument("--checks", type=int, default=4)
    p.add_argument("--every", type=float, default=5.0); p.add_argument("--no-a0", action="store_true")
    p.add_argument("--regs", help="start: save sensor registers 0x3000-0x31FF, 0x3E00-0x3EFF here while streaming")
    p.set_defaults(fn=step_phone)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
