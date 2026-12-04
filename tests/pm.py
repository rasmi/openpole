"""Protocol helpers for the PoleMaster conformance suite.

Everything here restates the behavior spec ("PoleMaster firmware behavior
spec").
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

import fx2bench as F

ROOT = Path(__file__).resolve().parent.parent
MARKER = b"\xAA\x11\xCC\xEE"
FRAME_BYTES = 1280 * 960

# Return to stock (spec): the FX2 loader's own firmware-load request, 0xA0, writing 1
# (hold the CPU in reset) to CPUCS at 0xE600. Our firmware answers it by handing USB
# back to the chip's built-in loader.
LOADER_REQUEST, CPUCS_ADDR = 0xA0, 0xE600

# pid.codes reserves 1209:0001 for testing; the release ID comes later (spec: USB ID).
TEST_VID, TEST_PID = 0x1209, 0x0001


@dataclass(frozen=True)
class Profile:
    name: str
    features: frozenset
    vid: int
    pid: int
    manufacturer: str
    product: str

    def with_usb_id(self, vid, pid):
        return replace(self, vid=vid, pid=pid)


PROFILES = {
    "openpole": Profile("openpole", frozenset({"d1", "desktop", "2015-requests", "ep1", "ep1-2015",
                                               "return-to-stock"}),
                        TEST_VID, TEST_PID, "OpenPole", "QHY-PoleMaster"),
    # QHY's firmware from the 2017 Android app (D1/D2/D3; no B4/B5/B6/B8)
    "qhy-android": Profile("qhy-android", frozenset({"d1", "desktop", "ep1"}),
                           0x1618, 0x0941, "QHY-CCD", "QHY5-II"),
    # QHY's 2015 desktop firmware (no D1/D2/D3)
    "qhy-2015": Profile("qhy-2015", frozenset({"desktop", "2015-requests", "ep1", "ep1-2015"}),
                        0x1618, 0x0941, "QHC-CCD", "QHY-PoleMaster"),
}
"""Features:
d1               D1/D2/D3 (the Android app's protocol)
desktop          the libqhyccd requests both QHY builds share (B3, B7, B9, BB, BD-CF)
2015-requests    B4, B5, B6, B8
ep1              the EP1 endpoints
ep1-2015         the 2015 EP1 single-shot commands 10, 11, 12, FF
return-to-stock  our command that hands the chip back to its loader
"""

def be(v: int, n: int) -> list[int]:
    return list(v.to_bytes(n, "big"))


@dataclass
class Status:
    """D2 status block."""
    raw: bytes

    @property
    def clock_mhz(self): return self.raw[0]
    @property
    def remaining_us(self): return int.from_bytes(self.raw[1:5], "big")
    @property
    def exposure_us(self): return int.from_bytes(self.raw[5:9], "big")
    @property
    def date(self): return tuple(self.raw[9:12])
    @property
    def a5(self): return self.raw[16]
    @property
    def buffered(self): return int.from_bytes(self.raw[19:22], "big")
    @property
    def width(self): return int.from_bytes(self.raw[28:30], "big")
    @property
    def height(self): return int.from_bytes(self.raw[30:32], "big")
    @property
    def bpp(self): return self.raw[32]
    @property
    def usb_speed(self): return self.raw[33]
    @property
    def eeprom_model(self): return tuple(self.raw[46:48])
    @property
    def guid(self): return bytes(self.raw[48:64])

    USED = set([0]) | set(range(1, 12)) | {16} | set(range(19, 22)) | set(range(28, 34)) | set(range(46, 64))


@dataclass
class Timing:
    """D3 timing block."""
    raw: bytes

    @property
    def cit(self): return int.from_bytes(self.raw[2:4], "big")
    @property
    def line_us(self): return int.from_bytes(self.raw[10:12], "big")
    @property
    def clock_mhz(self): return self.raw[12]
    @property
    def long_mode(self): return self.raw[13]
    @property
    def ss_counter(self): return int.from_bytes(self.raw[14:18], "big")
    @property
    def effective_us(self): return int.from_bytes(self.raw[18:22], "big")


def load_init_sequence() -> list[dict]:
    with open(ROOT / "data" / "init_sequence.csv") as f:
        return list(csv.DictReader(f))


def exposure_lines(e_us: int, llp: int = 3150, mhz: int = 24) -> int:
    """0x3012 for a mode-0 exposure at or below the threshold (spec: Exposure)."""
    return max(1, min(65000, (e_us // llp) * mhz))


def line_time_us(llp: int = 3150, mhz: int = 24) -> int:
    return llp // mhz


def threshold_us(llp: int = 3150, mhz: int = 24) -> float:
    """Longest exposure without a clock freeze: 65,000 lines (spec: Exposure)."""
    return 65000 * llp / mhz


def freeze_ticks(e_us: int, llp: int = 3150, mhz: int = 24) -> int:
    """Clock-freeze length for an A3 exposure above the threshold."""
    return round((e_us - threshold_us(llp, mhz)) / 1000)


class PoleMaster:
    """A camera on the bench, with the spec's requests as methods."""

    def __init__(self, firmware, profile: Profile, *, eeprom: Optional[bytes] = None,
                 sensor_regs: Optional[dict] = None, speed: str = "high"):
        self.profile = profile
        self.bench = F.Bench(firmware, eeprom=eeprom, sensor_regs=sensor_regs, speed=speed)
        self.sensor = self.bench.sensor

    def close(self):
        self.bench.close()

    # --- passthroughs -------------------------------------------------------
    def power_on(self):
        return self.bench.power_on()

    def run_ms(self, ms):
        self.bench.run_ms(ms)

    def now_ms(self):
        return self.bench.now_us() / 1000

    def control(self, *a, **k):
        return self.bench.control(*a, **k)

    # --- vendor requests ------------------------------------------------------
    def vout(self, req, wValue=0, wIndex=0, data=b"", **k) -> F.Control:
        return self.bench.control(0x40, req, wValue, wIndex, bytes(data), **k)

    def vin(self, req, wValue=0, wIndex=0, length=64, **k) -> F.Control:
        return self.bench.control(0xC0, req, wValue, wIndex, length, **k)

    def d1(self, *payload, settle_ms: float = 2) -> F.Control:
        data = bytes(payload) + bytes(16 - len(payload))
        r = self.vout(0xD1, 0, 0, data)
        assert r.ok, f"D1 {bytes(payload).hex(' ')} failed: {r.status}"
        if settle_ms:
            self.run_ms(settle_ms)
        return r

    def d2(self) -> Status:
        r = self.vin(0xD2, 0, 0, 64)
        assert r.ok and len(r.data) == 64, f"D2 failed: {r.status} {len(r.data)}"
        return Status(r.data)

    def d3(self) -> Timing:
        r = self.vin(0xD3, 0, 0, 64)
        assert r.ok and len(r.data) == 64, f"D3 failed: {r.status} {len(r.data)}"
        return Timing(r.data)

    # D1 commands
    def init(self, mode=0, v1=1, v2=1, settle_ms=300):
        return self.d1(0xA0, mode, *be(v1, 2), *be(v2, 2), settle_ms=settle_ms)

    def set_clock(self, n):
        return self.d1(0xA1, n)

    def set_exposure(self, us, settle_ms=2):
        return self.d1(0xA3, *be(us, 4), settle_ms=settle_ms)

    def set_gain(self, analog, red, green, blue, a2=2, a3=2):
        return self.d1(0xA4, *be(analog, 2), *be(red, 2), *be(a2, 2), *be(green, 2), *be(a3, 2), *be(blue, 2))

    def a6(self, sub, settle_ms=2):
        return self.d1(0xA6, sub, settle_ms=settle_ms)

    # desktop (libqhyccd) requests
    def bb(self, reg, val):
        r = self.vout(0xBB, 0, reg, be(val, 2))
        assert r.ok, f"BB {reg:04X} failed: {r.status}"
        return r

    def c1(self, ticks, req=0xC1):
        r = self.vout(req, 0, 0, be(ticks, 4))
        assert r.ok, f"{req:02X} failed: {r.status}"
        self.run_ms(2)
        return r

    def c8(self, n, req=0xC8):
        r = self.vout(req, 0, 0, bytes([n]))
        assert r.ok, f"{req:02X} failed: {r.status}"
        self.run_ms(2)
        return r

    def desktop_connect(self, settle_ms=400):
        """What a desktop host can do on any build: write the sensor setup with BB
        (the A0 sequence's sensor writes), then B3 to start streaming."""
        for s in load_init_sequence():
            if s["kind"] == "write":
                self.bb(int(s["register"], 16), int(s["value"], 16))
        r = self.vout(0xB3)
        assert r.ok, f"B3 failed: {r.status}"
        self.run_ms(settle_ms)

    def connect_like_app(self):
        """What the Android app sends at connect: A0 mode 0 (values 1, 1), then A6 00."""
        self.init(0, 1, 1)
        self.a6(0x00, settle_ms=10)

    # --- EP1 -------------------------------------------------------------------
    def ep1(self, *payload) -> bool:
        return self.bench.ep1_out(bytes(payload))

    def ep1_read(self, timeout_ms=50):
        return self.bench.ep1_in(timeout_ms)

    # --- observations ------------------------------------------------------------
    def sensor_writes(self, since: int = 0):
        return [(r, v) for _, r, v in self.sensor.writes[since:]]

    def mark(self):
        """Snapshot of the logs so a test can look only at what happens next."""
        b = self.bench
        return dict(t=b.now_us(), stream=len(b.stream), writes=len(self.sensor.writes),
                    i2c=len(b.i2c_log), ports=len(b.port_log), cpucs=len(b.cpucs_log),
                    ifc=len(b.ifconfig_log), fiforeset=len(b.fiforeset_log),
                    frames=len(b.sensor_frames), falls=len(b.fv_falls))

    def frames(self, mark=None):
        return self.bench.frames(mark["stream"] if mark else 0)

    def markers_since(self, mark):
        return [e for e in self.bench.stream[mark["stream"]:] if e.kind == "cpu" and e.head[:4] == MARKER]

    def fv_falls_since(self, mark):
        return self.bench.fv_falls[mark["falls"]:]

    def i2c_since(self, mark):
        return self.bench.i2c_log[mark["i2c"]:]

    def cpucs_since(self, mark):
        return self.bench.cpucs_log[mark["cpucs"]:]

    def freezes(self, mark):
        """Clock freezes (CPUCS bit 1 cleared, then set) since mark, as [t_off, t_on]
        in us; t_on is None while the clock is still off."""
        out = []
        for t, v, _ in self.cpucs_since(mark):
            if not v & 0x02 and (not out or out[-1][1] is not None):
                out.append([t, None])
            elif v & 0x02 and out and out[-1][1] is None:
                out[-1][1] = t
        return out

    def run_until_frozen(self, mark, limit_ms=60_000, step_ms=10):
        """Run until a clock freeze is in progress; returns its start time (us)."""
        end = self.now_ms() + limit_ms
        while self.now_ms() < end:
            f = self.freezes(mark)
            if f and f[-1][1] is None:
                return f[-1][0]
            self.run_ms(step_ms)
        raise AssertionError("no clock freeze started")

    def run_until_freezes(self, mark, n, limit_ms=120_000, step_ms=250):
        """Run until n freezes since mark have finished; returns them."""
        end = self.now_ms() + limit_ms
        while self.now_ms() < end:
            done = [f for f in self.freezes(mark) if f[1] is not None]
            if len(done) >= n:
                return done
            self.run_ms(step_ms)
        raise AssertionError(f"only {len(self.freezes(mark))} clock freezes")

    def marked(self, mark, t_us, within_us=2000):
        """Whether a frame marker followed the frame start at t_us."""
        return any(0 <= e.t_us - t_us < within_us for e in self.markers_since(mark))

    def pin_changes(self, port, bit, mark=None):
        return self.bench.pin_changes(port, bit, mark["t"] if mark else 0.0)

    def pin(self, port, bit, at_us=None):
        return self.bench.pin(port, bit, at_us)

    @property
    def cpucs(self):
        return self.bench.x[0xE600]

    @property
    def ifconfig(self):
        return self.bench.x[0xE601]
