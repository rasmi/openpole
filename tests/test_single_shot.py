"""D1 single-shot mode (spec: Single-shot mode)."""
import pytest

from pm import line_time_us

pytestmark = pytest.mark.requires("d1")

MHZ = {0: 12, 1: 24, 2: 48}
LLP = 3150
QHY_LOOP = "QHY times the single-shot hold with a busy loop that runs a few percent long"


def ss_lines(e_us, mhz):
    return max(1, int(e_us * mhz / LLP))


def ss_hold_ms(e_us, mhz):
    return (e_us - 2000 * line_time_us(LLP, mhz)) // 1000


@pytest.fixture
def armed(device):
    """A0 mode 1: single-shot mode, armed."""
    device.init(1, 1, 1, settle_ms=400)
    return device


def clock(dev, n):
    if n != 0:
        dev.set_clock(n)
        dev.run_ms(10)


def trigger(dev):
    m = dev.mark()
    t0 = dev.bench.now_us()
    dev.a6(0x00)
    return m, t0


def test_a3_only_stores_in_mode1(armed):
    m = armed.mark()
    armed.set_exposure(123_456)
    assert not armed.sensor_writes(m["writes"])
    assert armed.d2().exposure_us == 123_456


@pytest.mark.parametrize("n", [0, 1, 2], ids=["12MHz", "24MHz", "48MHz"])
@pytest.mark.parametrize("e", [100, 30_000, 100_000])
def test_short_single_shot(armed, n, e):
    clock(armed, n)
    mhz = MHZ[n]
    armed.set_exposure(e)
    m, t0 = trigger(armed)
    armed.run_ms(4 * 986 * LLP / mhz / 1000 + 100)
    assert armed.sensor_writes(m["writes"]) == [(0x3012, ss_lines(e, mhz))]
    marks = armed.markers_since(m)
    assert len(marks) == 2, "a marker, one frame, a closing marker"
    frames = armed.frames(m)
    assert frames[0].complete, [f.nbytes for f in frames]
    assert frames[1].nbytes == 0, "nothing after the closing marker"
    exp = ss_lines(e, mhz) * LLP / mhz
    assert abs(frames[0].exposure_us - exp) < LLP / mhz
    assert armed.ifconfig == 0x40
    assert armed.pin("A", 3) == 0
    assert not armed.freezes(m)


def test_marker_follows_second_frame_start(armed):
    armed.set_exposure(50_000)
    m, t0 = trigger(armed)
    armed.run_ms(1_200)
    falls = [t for t, _, _ in armed.fv_falls_since(m) if t > t0]
    marks = [e.t_us for e in armed.markers_since(m)]
    assert abs(marks[0] - falls[1]) < 1_000, "the frame interrupt comes back on after two PA0 falls"
    assert abs(marks[1] - falls[2]) < 1_000, "the closing marker is the next frame start"
    t_stop = [t for t, v in armed.bench.ifconfig_log[m["ifc"]:] if v == 0x40 and t > marks[1]]
    assert t_stop and t_stop[0] - marks[1] < 20_000, "FIFO stopped when PA0 rises again"


@pytest.mark.slow
@pytest.mark.parametrize("n", [0, 1, 2], ids=["12MHz", "24MHz", "48MHz"])
def test_long_single_shot_writes_and_pa3(armed, n):
    clock(armed, n)
    mhz = MHZ[n]
    e = 2_000_000
    armed.set_exposure(e)
    m, t0 = trigger(armed)
    fr = armed.run_until_freezes(m, 1, limit_ms=6_000, step_ms=100)
    armed.run_ms(4 * 986 * LLP / mhz / 1000)
    assert armed.sensor_writes(m["writes"]) == [(0x3012, 2000)]
    t_off, t_on = fr[0]
    marks = [x.t_us for x in armed.markers_since(m)]
    assert len(marks) == 2
    assert 0 <= t_off - marks[0] < 1_000, "the hold starts right after the first marker"
    mid = (t_off + t_on) / 2
    assert armed.pin("A", 3, mid) == 1 and armed.pin("A", 3, t_on + 2_000) == 0
    assert armed.ifconfig == 0x40


@pytest.mark.slow
@pytest.mark.parametrize("n", [0, 1, 2], ids=["12MHz", "24MHz", "48MHz"])
@pytest.mark.parametrize("e", [1_000_000, pytest.param(2_500_000, marks=pytest.mark.deviates(["qhy-android"], QHY_LOOP))])
def test_long_single_shot_timing(armed, n, e):
    clock(armed, n)
    mhz = MHZ[n]
    armed.set_exposure(e)
    m, t0 = trigger(armed)
    t_off, t_on = armed.run_until_freezes(m, 1, limit_ms=6_000, step_ms=100)[0]
    assert abs((t_on - t_off) - ss_hold_ms(e, mhz) * 1000) <= 1_000
    armed.run_ms(4 * 986 * LLP / mhz / 1000)
    f = armed.frames(m)[0]
    assert f.complete
    assert abs(f.exposure_us - e) <= 1_500, f"{f.exposure_us:.0f} us for {e} us"


@pytest.mark.slow
@pytest.mark.deviates(["qhy-android"], "QHY's busy loop stretches while it services USB requests")
def test_hold_timing_unaffected_by_polling(armed):
    e = 2_000_000
    armed.set_exposure(e)
    m, t0 = trigger(armed)
    armed.run_until_frozen(m, limit_ms=2_000)
    while armed.cpucs & 0x02 == 0:
        armed.d2()
        armed.run_ms(20)
    t_off, t_on = armed.freezes(m)[0]
    assert abs((t_on - t_off) - ss_hold_ms(e, 12) * 1000) <= 1_000


@pytest.mark.slow
def test_d2_reports_hold_progress(armed):
    armed.set_exposure(2_000_000)
    m, t0 = trigger(armed)
    armed.run_until_frozen(m, limit_ms=2_000)
    armed.run_ms(100)
    t1 = armed.bench.now_us()
    r1 = armed.d2().remaining_us
    armed.run_ms(500)
    t2 = armed.bench.now_us()
    r2 = armed.d2().remaining_us
    assert 0 < r2 < r1 < 2_000_000
    assert abs((r1 - r2) - (t2 - t1)) < 25_000
    armed.run_until_freezes(m, 1, limit_ms=3_000)
    assert armed.d2().remaining_us == 0


@pytest.mark.slow
@pytest.mark.parametrize("sub", [0x11, 0x66, 0xFF])
def test_a6_ends_hold_early(armed, sub):
    armed.set_exposure(3_000_000)
    m, t0 = trigger(armed)
    t_off = armed.run_until_frozen(m, limit_ms=2_000)
    armed.run_ms(200)
    armed.a6(sub)
    fr = armed.freezes(m)[0]
    assert fr[1] is not None and fr[1] - t_off < 250_000


@pytest.mark.slow
@pytest.mark.parametrize("sub", [0x22, 0x44])
def test_a6_stop_and_restart_ignored_during_hold(armed, sub):
    """Stop (22) and restart (44) the sensor are video-mode commands. In single-shot
    mode they do nothing: the hold goes on and the sensor is not touched."""
    armed.set_exposure(3_000_000)
    m, t0 = trigger(armed)
    armed.run_until_frozen(m, limit_ms=2_000)
    armed.run_ms(200)
    m2 = armed.mark()
    armed.a6(sub)
    armed.run_ms(500)
    assert armed.freezes(m)[0][1] is None, "the hold is still running"
    assert not armed.sensor_writes(m2["writes"])


@pytest.mark.slow
@pytest.mark.deviates(["qhy-android"], "QHY restarts the trigger during a hold and leaves the clock stopped")
def test_a6_00_ignored_during_hold(armed):
    armed.set_exposure(1_500_000)
    m, t0 = trigger(armed)
    armed.run_until_frozen(m, limit_ms=2_000)
    m2 = armed.mark()
    armed.a6(0x00)
    armed.run_ms(3_000)
    assert len(armed.freezes(m)) == 1
    assert len(armed.markers_since(m)) == 2
    assert not armed.sensor_writes(m2["writes"])


def test_second_shot(armed):
    armed.set_exposure(20_000)
    trigger(armed)
    armed.run_ms(1_200)
    m, _ = trigger(armed)
    armed.run_ms(1_200)
    assert len(armed.markers_since(m)) == 2
    assert armed.frames(m)[0].complete


# --- with EP1 -----------------------------------------------------------------------

@pytest.mark.slow
@pytest.mark.requires("ep1")
@pytest.mark.deviates(["qhy-android"], "QHY's EP1 FF write races with its hold loop and has no effect here")
def test_ep1_ff_ends_hold(armed):
    armed.set_exposure(3_000_000)
    m, t0 = trigger(armed)
    t_off = armed.run_until_frozen(m, limit_ms=2_000)
    armed.run_ms(200)
    assert armed.ep1(0xFF)
    armed.run_ms(5)
    fr = armed.freezes(m)[0]
    assert fr[1] is not None and fr[1] - t_off < 250_000


@pytest.mark.slow
@pytest.mark.requires("ep1")
def test_ep1_in_reports_hold_in_us(armed):
    armed.ep1_read()                      # the zero-length packet armed at boot
    armed.set_exposure(2_000_000)
    m, t0 = trigger(armed)
    armed.run_until_frozen(m, limit_ms=2_000)
    armed.run_ms(300)
    armed.ep1_read()                      # each read returns the value as of the previous read
    armed.run_ms(5)
    d = armed.ep1_read()
    assert len(d) == 8 and d[:4] == bytes(4)
    rem = int.from_bytes(d[4:], "big")
    assert 1_000_000 < rem < 1_476_000, rem


# --- D3 during a single shot ----------------------------------------------------------------

@pytest.mark.slow
@pytest.mark.deviates(["qhy-android"], "QHY's D3 progress counts busy-loop passes, not milliseconds")
def test_d3_progress_counts_milliseconds_held(armed):
    """Spec: D3 bytes 14-17."""
    e = 2_000_000
    hold = ss_hold_ms(e, 12)
    armed.set_exposure(e)
    m, t0 = trigger(armed)
    t_off = armed.run_until_frozen(m, limit_ms=2_000, step_ms=5)
    armed.run_ms(500)
    held = (armed.bench.now_us() - t_off) / 1000
    assert abs(armed.d3().ss_counter - held) <= 3
    armed.run_until_freezes(m, 1, limit_ms=3_000)
    assert armed.d3().ss_counter == hold


@pytest.mark.slow
def test_d3_effective_exposure_includes_hold(armed):
    """Spec: D3 bytes 18-21 = lines x t + hold ms x 1,000 for a single shot."""
    e = 2_000_000
    armed.set_exposure(e)
    m, t0 = trigger(armed)
    armed.run_until_frozen(m, limit_ms=2_000, step_ms=5)
    assert armed.d3().effective_us == 2000 * line_time_us(LLP, 12) + ss_hold_ms(e, 12) * 1000
