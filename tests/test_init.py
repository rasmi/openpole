"""D1 A0: sensor reset and init (spec: Sensor setup)."""
import pytest

from pm import FRAME_BYTES, MARKER, load_init_sequence

pytestmark = pytest.mark.requires("d1")

SEQ = load_init_sequence()
SENSOR_STEPS = [s for s in SEQ if s["kind"] in ("write", "read-modify")]


def expected_writes(sensor_before_rmw):
    """The A0 sensor writes in order. sensor_before_rmw(reg) gives the value the
    sensor holds when the firmware reads a read-modify-write register."""
    out = []
    pending = None
    for s in SEQ:
        if s["kind"] == "read-modify":
            pending = int(s["register"], 16)
            continue
        if s["kind"] != "write":
            continue
        reg, val = int(s["register"], 16), int(s["value"], 16)
        if pending == reg:
            val = rmw_result(reg, sensor_before_rmw(reg))
            pending = None
        out.append((reg, val))
    return out


def rmw_result(reg, before):
    # A0 sets the maximum analog gain (spec: Sensor setup, step 6): bits 5-4 of 0x30B0
    # and bits 9-8 of 0x3EE4 become 0b11, keeping the other bits.
    if reg == 0x30B0:
        return (before & ~0x0030) | 0x0030
    if reg == 0x3EE4:
        return (before & ~0x0300) | 0x0300
    raise AssertionError(reg)


QHY_GAIN = "QHY's Android build overwrites 0x3EE4 with 0x0300 instead of keeping its other bits"


def simulate_values():
    """Register values as the A0 sequence leaves them just before each RMW."""
    vals = {}
    for s in SEQ:
        if s["kind"] == "write":
            vals[int(s["register"], 16)] = int(s["value"], 16)
        if s["kind"] == "read-modify":
            break
    return vals


def a0(dev, mode):
    m = dev.mark()
    dev.init(mode, 1, 1, settle_ms=400)
    return m


def test_a0_reset_pulse(device):
    m = a0(device, 0)
    pa1 = device.pin_changes("A", 1, m)
    lows = [(t, lvl) for t, lvl in pa1 if lvl == 0]
    assert lows, "PA1 never went low"
    t_low = lows[0][0]
    t_high = next(t for t, lvl in pa1 if t > t_low and lvl == 1)
    assert 4000 <= t_high - t_low <= 6500, f"PA1 low for {t_high - t_low:.0f} us, expected about 5 ms"
    first_write = device.sensor.writes[m["writes"]][0]
    assert first_write > t_high, "the first sensor write must follow the reset pulse"


SENSOR_INIT_EXTCLKS = 150_000   # MT9M034 datasheet Rev B, p.54, Table 24 t5


def assert_waits_for_sensor_init(device, m):
    """No sensor transaction until 150,000 EXTCLK cycles after RESET_BAR (PA1) rises.
    EXTCLK is CLKOUT, the FX2 clock at that moment."""
    pa1 = device.pin_changes("A", 1, m)
    t_low = next(t for t, lvl in pa1 if lvl == 0)
    t_high = next(t for t, lvl in pa1 if t > t_low and lvl == 1)
    mhz = None
    for t, v, _ in device.bench.cpucs_log:
        if t <= t_high:
            mhz = {0: 12, 1: 24, 2: 48}[(v >> 3) & 3]
    wait_us = SENSOR_INIT_EXTCLKS / mhz
    first = next(tr for tr in device.i2c_since(m) if tr.t_us > t_high)
    assert first.t_us - t_high >= wait_us, (
        f"first sensor transaction {first.t_us - t_high:.0f} us after reset at {mhz} MHz; "
        f"the sensor needs {wait_us:.0f} us")


def test_a0_waits_for_sensor_init(device):
    assert_waits_for_sensor_init(device, a0(device, 0))


@pytest.mark.deviates(["qhy-android", "qhy-2015"],
                       "QHY waits about 5 ms after the reset, short of the 6.25 ms needed at 24 MHz")
def test_a0_again_while_streaming_waits_for_sensor_init(live):
    """PoleFaster's reconnect: A0 again on a camera that is streaming, now at 24 MHz."""
    live.run_ms(500)
    m = live.mark()
    live.init(0, 1, 1, settle_ms=400)
    assert_waits_for_sensor_init(live, m)


def i2c_end_us(tr):
    """When a transaction ends: the address byte and the data, 9 clocks each."""
    return tr.t_us + (1 + len(tr.data)) * 9 * 1000 / tr.khz


def assert_waits_after_writes(device, m):
    """Each "wait" step that follows a sensor write: nothing goes to the sensor for that
    many ms after the write ends. These are QHY's EZUSB_Delay(10) calls in its A0."""
    i2c = device.i2c_since(m)
    writes = [i for i, tr in enumerate(i2c) if not tr.read and len(tr.data) == 4]
    n = 0
    prev_kind = None
    checked = 0
    for s in SEQ:
        if s["kind"] == "write":
            n += 1
        elif s["kind"] == "wait" and prev_kind == "write":
            i = writes[n - 1]
            gap = i2c[i + 1].t_us - i2c_end_us(i2c[i])
            reg = i2c[i].data[0] << 8 | i2c[i].data[1]
            assert gap >= int(s["value"]) * 1000, (
                f"step {s['step']}: {gap / 1000:.2f} ms after the write to {reg:04X}, "
                f"expected at least {s['value']} ms")
            checked += 1
        prev_kind = s["kind"]
    assert checked == 3


def test_a0_waits_after_soft_reset_and_analog_setup(device):
    assert_waits_after_writes(device, a0(device, 0))


def test_a0_again_while_streaming_waits_after_soft_reset_and_analog_setup(live):
    """PoleFaster's reconnect: A0 again on a camera that is streaming."""
    live.run_ms(500)
    m = live.mark()
    live.init(0, 1, 1, settle_ms=400)
    assert_waits_after_writes(live, m)


@pytest.mark.deviates(["qhy-android"], QHY_GAIN)
def test_a0_mode0_sensor_sequence(device):
    m = a0(device, 0)
    got = device.sensor_writes(m["writes"])
    vals = simulate_values()
    exp = expected_writes(lambda r: vals[r])
    assert len(got) == len(exp), f"{len(got)} sensor writes, expected {len(exp)}"
    for i, (g, e) in enumerate(zip(got, exp)):
        assert g == e, f"write {i + 1}: got {g[0]:04X}={g[1]:04X}, expected {e[0]:04X}={e[1]:04X}"


def test_a0_sequence_matches_qhy_apart_from_3ee4(device):
    """Every A0 write matches QHY's, except the other bits of 0x3EE4 at the gain step."""
    m = a0(device, 0)
    vals = simulate_values()
    mask = lambda ws: [(r, v & 0x0300 if r == 0x3EE4 and i == idx else v) for i, (r, v) in enumerate(ws)]
    exp = expected_writes(lambda r: vals[r])
    idx = max(i for i, (r, _) in enumerate(exp) if r == 0x3EE4)
    assert mask(device.sensor_writes(m["writes"])) == mask(exp)


def test_a0_sequencer_program(device):
    a0(device, 0)
    seq = [int(s["value"], 16) for s in SEQ if s["kind"] == "write" and s["register"] == "3086"]
    assert len(seq) == 276
    assert device.sensor.sequencer == seq


def test_a0_rmw_reads_the_sensor(device):
    """The two analog-gain steps read the register from the sensor before writing it."""
    m = a0(device, 0)
    i2c = device.i2c_since(m)
    for reg in (0x30B0, 0x3EE4):
        hi, lo = reg >> 8, reg & 0xFF
        idx = [i for i, t in enumerate(i2c)
               if t.addr == 0x10 and not t.read and t.data == [hi, lo]]
        assert idx, f"no address-only write before reading {reg:04X}"
        nxt = i2c[idx[0] + 1]
        assert nxt.addr == 0x10 and nxt.read and len(nxt.data) == 2


def _times(dev, m, reg, val):
    return [t for t, r, v in dev.sensor.writes[m["writes"]:] if r == reg and v == val]


def test_a0_mode0_clock_and_fifo_order(device):
    m = a0(device, 0)
    cpucs = [(t, v) for t, v, _ in device.cpucs_since(m)]
    assert [v for _, v in cpucs] == [0x02, 0x0A], f"CPUCS writes {[hex(v) for _, v in cpucs]}"
    t12, t24 = cpucs[0][0], cpucs[1][0]
    assert _times(device, m, 0x3064, 0x1802)[0] < t12 < _times(device, m, 0x3002, 0x0004)[0]
    t_gain = _times(device, m, 0x305C, 0x00FF)[0]
    t_exp = _times(device, m, 0x3012, 0x0090)[0]
    assert t_gain < t24 < t_exp
    ifc = [(t, v) for t, v in device.bench.ifconfig_log[m["ifc"]:]]
    assert any(v == 0x43 and t_gain < t < t24 for t, v in ifc), "IFCONFIG 0x43 before switching to 24 MHz"
    rst = [v for t, v in device.bench.fiforeset_log[m["fiforeset"]:] if t_gain < t < t24]
    assert rst[:3] == [0x80, 0x02, 0x00]
    x = device.bench.x
    assert x[0xE618] & 0x09 == 0x08, "EP2 FIFO: AUTOIN, 8-bit"
    assert x[0xE609] & 0x04, "FIFOPINPOLAR: SLWR active high"
    assert device.ifconfig == 0x43
    assert device.cpucs == 0x0A


def test_a0_mode0_streams_marked_frames(device):
    m = a0(device, 0)
    device.run_ms(700)
    frames = [f for f in device.frames(m)]
    full = [f for f in frames if f.complete]
    assert len(full) >= 4, f"only {len(full)} complete frames: {[f.nbytes for f in frames]}"
    for f in full:
        assert f.marker[:4] == MARKER
        assert f.marker_len == 5


def test_marker_fifth_byte_is_zero(live):
    m = live.mark()
    live.run_ms(400)
    ms = live.markers_since(m)
    assert ms and all(e.head[4] == 0 for e in ms)


def test_a0_does_not_skip_a_marker(device):
    """A0 leaves the marker skip off: the first frame start after the FIFO starts is marked.
    (Only BD, C1 and an A3 that enters or leaves long mode skip one.)"""
    m = a0(device, 0)
    device.run_ms(600)
    falls = device.fv_falls_since(m)
    marks = device.markers_since(m)
    t_fifo = next(t for t, v in device.bench.ifconfig_log[m["ifc"]:] if v == 0x43)
    after = [t for t, _, _ in falls if t > t_fifo]
    assert len(after) >= 3
    for t in after[:3]:
        assert any(0 <= e.t_us - t < 2000 for e in marks), f"no marker after the frame start at {t:.0f} us"


def test_frame_period(live):
    m = live.mark()
    live.run_ms(800)
    ts = [e.t_us for e in live.markers_since(m)]
    assert len(ts) >= 5
    periods = [b - a for a, b in zip(ts, ts[1:])]
    # frame_length_lines 986 x 3,150 clocks at 24 MHz
    for p in periods:
        assert abs(p - 986 * 3150 / 24) < 300, periods


def test_pa3_toggles_each_frame(live):
    m = live.mark()
    live.run_ms(800)
    n_marks = len(live.markers_since(m))
    toggles = len(live.pin_changes("A", 3, m))
    assert n_marks >= 5
    assert abs(toggles - n_marks) <= 1


@pytest.mark.deviates(["qhy-android"], QHY_GAIN)
@pytest.mark.parametrize("mode", [1, 2, 0x55, 0xFF])
def test_a0_init_only_sequence(device, mode):
    """Modes other than 0 run the same sequence without the mode-0 tail (3012 = 0x0090)."""
    m = a0(device, mode)
    vals = simulate_values()
    assert device.sensor_writes(m["writes"]) == expected_writes(lambda r: vals[r])[:-1]


def test_a0_mode1(device):
    m = a0(device, 1)
    assert [v for _, v, _ in device.cpucs_since(m)] == [0x02]
    assert device.ifconfig == 0x40
    assert device.pin("A", 3) == 0
    device.run_ms(600)
    assert not device.markers_since(m), "mode 1 sends nothing until triggered"
    st = device.d2()
    assert st.clock_mhz == 12
    assert st.exposure_us == 200_000


@pytest.mark.parametrize("mode", [2, 0x55, 0xFF])
def test_a0_other_mode_init_only(device, mode):
    m = a0(device, mode)
    device.run_ms(400)
    assert not device.markers_since(m)


def test_a0_twice_restarts_cleanly(live):
    m = live.mark()
    live.init(0, 1, 1, settle_ms=400)
    live.run_ms(500)
    full = [f for f in live.frames(m) if f.complete]
    assert len(full) >= 2
