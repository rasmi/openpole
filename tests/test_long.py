"""Long exposures and the clock freeze (spec: Exposure; Pixel streaming, clock
freeze; Long exposures over 8.5 s; BD/C1, C8/C9)."""
import pytest

from pm import exposure_lines, freeze_ticks, threshold_us

MHZ = {0: 12, 1: 24, 2: 48}
QHY_TICK = "QHY's tick is 2 ms at 24 MHz and 4 ms at 12 MHz, and its threshold is 65,000 x floor(L / f)"
QHY_THRESHOLD = "QHY's threshold is 65,000 x floor(L / f), so its freeze is 16-41 ms too long"

# A tick is 1 ms; the freeze rounds to whole ticks.
TICK_TOL_US = 1_000
EXPOSURE_TOL_US = 1_500


def clock_params(deviating):
    return [pytest.param(n, id=f"{MHZ[n]}MHz",
                         marks=[pytest.mark.deviates(["qhy-android"], QHY_TICK)] if MHZ[n] in deviating else [])
            for n in (0, 1, 2)]


def long_exposure_for(mhz, extra_ms=1_500):
    return int(threshold_us(mhz=mhz)) + extra_ms * 1000


# --- D1 A3 above the threshold ------------------------------------------------------

@pytest.mark.requires("d1")
def test_a3_enters_long_mode(live):
    m = live.mark()
    live.set_exposure(10_000_000)
    assert live.sensor_writes(m["writes"]) == [(0x3012, 65000)]
    t = live.d3()
    assert t.long_mode == 1
    assert t.cit == 65000
    assert live.d2().exposure_us == 10_000_000


@pytest.mark.requires("d1")
@pytest.mark.deviates(["qhy-android"], QHY_THRESHOLD)
@pytest.mark.parametrize("mhz", [12, 24, 48])
def test_threshold(live, mhz):
    """The longest exposure without a freeze is 65,000 true line times."""
    live.set_clock({12: 0, 24: 1, 48: 2}[mhz])
    e = int(threshold_us(mhz=mhz))
    m = live.mark()
    live.set_exposure(e)
    assert live.sensor_writes(m["writes"]) == [(0x3012, exposure_lines(e, mhz=mhz))]
    assert live.d3().long_mode == 0


@pytest.mark.requires("d1")
def test_just_above_threshold_is_long(live):
    live.set_exposure(int(threshold_us()) + 1_000)
    assert live.d3().long_mode == 1


@pytest.mark.requires("d1")
@pytest.mark.deviates(["qhy-android"], QHY_THRESHOLD)
def test_between_qhy_and_true_threshold_is_short(live):
    m = live.mark()
    live.set_exposure(8_520_000)
    assert live.d3().long_mode == 0
    assert live.sensor_writes(m["writes"]) == [(0x3012, exposure_lines(8_520_000))]


@pytest.mark.slow
@pytest.mark.requires("d1")
@pytest.mark.parametrize("n", clock_params({12, 24, 48}))
def test_long_freeze_length(live, n):
    live.set_clock(n)
    mhz = MHZ[n]
    e = long_exposure_for(mhz)
    m = live.mark()
    live.set_exposure(e)
    for t_off, t_on in live.run_until_freezes(m, 2):
        assert abs((t_on - t_off) - freeze_ticks(e, mhz=mhz) * 1000) <= TICK_TOL_US


@pytest.mark.slow
@pytest.mark.requires("d1")
@pytest.mark.parametrize("n", clock_params({12, 24, 48}))
def test_long_measured_exposure(live, n):
    """The requirement: a long exposure lasts as long as requested, to within 1 ms."""
    live.set_clock(n)
    mhz = MHZ[n]
    e = long_exposure_for(mhz, extra_ms=2_345)
    m = live.mark()
    live.set_exposure(e)
    fr = live.run_until_freezes(m, 2)
    # the frame whose marker starts the first freeze is the first long one
    frames = [f for f in live.frames(m) if f.complete and f.marker_t_us > fr[0][0] - 100_000 and f.exposure_us]
    assert frames, [(f.nbytes, f.exposure_us) for f in live.frames(m)]
    for f in frames:
        assert abs(f.exposure_us - e) <= EXPOSURE_TOL_US, f"{f.exposure_us:.0f} us for {e} us"


@pytest.mark.slow
@pytest.mark.requires("d1")
@pytest.mark.parametrize("n", clock_params({12, 24}))
def test_freeze_follows_marker_after_15_ticks(live, n):
    """PA3 goes high at the marked frame start; 15 ticks later the clock stops and PA3 goes low."""
    live.set_clock(n)
    m = live.mark()
    live.set_exposure(long_exposure_for(MHZ[n]))
    for t_off, _ in live.run_until_freezes(m, 2):
        t_mark = max(e.t_us for e in live.markers_since(m) if e.t_us < t_off)
        assert abs((t_off - t_mark) - 15_000) <= TICK_TOL_US, f"wait {t_off - t_mark:.0f} us"
        assert live.pin("A", 3, t_off - 1_000) == 1
        assert live.pin("A", 3, t_off + 1_000) == 0


@pytest.mark.slow
@pytest.mark.requires("d1")
@pytest.mark.parametrize("n", clock_params({24}))
def test_d2_reports_remaining_freeze(live, n):
    if n == 0:
        pytest.skip("covered at 24 and 48 MHz")
    live.set_clock(n)
    m = live.mark()
    live.set_exposure(long_exposure_for(MHZ[n], extra_ms=1_000))
    live.run_until_frozen(m)
    live.run_ms(100)
    t1 = live.bench.now_us()
    r1 = live.d2().remaining_us
    live.run_ms(300)
    t2 = live.bench.now_us()
    r2 = live.d2().remaining_us
    assert r1 > 0 and r1 % 1000 == 0
    assert abs((r1 - r2) - (t2 - t1)) <= 2_000, (r1, r2, t2 - t1)
    live.run_until_freezes(m, 1)
    assert live.d2().remaining_us == 0


@pytest.mark.slow
@pytest.mark.requires("d1")
@pytest.mark.parametrize("sub", [0x11, 0x22, 0x66, 0xFF])
def test_a6_ends_freeze_early(live, sub):
    live.set_clock(2)
    m = live.mark()
    live.set_exposure(long_exposure_for(48, extra_ms=3_000))
    t_off = live.run_until_frozen(m)
    live.run_ms(200)
    live.a6(sub)
    fr = live.freezes(m)[-1]
    assert fr[1] is not None, "CLKOUT must be back on"
    assert fr[1] - t_off < 300_000
    if sub == 0x11:
        assert live.d3().long_mode == 1, "A6 11 keeps long mode on"


@pytest.mark.slow
@pytest.mark.requires("d1")
@pytest.mark.parametrize("sub", [0x11, 0x22] + [
    pytest.param(s, marks=pytest.mark.deviates(["qhy-android"], "QHY's A6 66 and FF end the freeze without "
                                               "clearing the countdown, so D2 keeps the old value"))
    for s in (0x66, 0xFF)])
def test_a6_early_end_clears_d2_remaining(live, sub):
    """Behavior deviation for 66 and FF (spec: Clock freeze)."""
    live.set_clock(2)
    m = live.mark()
    live.set_exposure(long_exposure_for(48, extra_ms=3_000))
    live.run_until_frozen(m)
    live.run_ms(200)
    live.a6(sub)
    assert live.d2().remaining_us == 0


QHY_STALE = "QHY's Android build clears D2's remaining time only for A6 11 and 22"


@pytest.mark.slow
@pytest.mark.requires("d1")
@pytest.mark.deviates(["qhy-android"], QHY_STALE)
@pytest.mark.parametrize("cause", ["long_a3", "short_a3", "c1", "bf"])
def test_any_early_end_clears_d2_remaining(live, cause):
    """Whenever a freeze is cut short, D2 reports 0 remaining until the next freeze
    (spec: Clock freeze)."""
    live.set_clock(2)
    m = live.mark()
    live.set_exposure(long_exposure_for(48, extra_ms=3_000))
    live.run_until_frozen(m)
    live.run_ms(200)
    if cause == "long_a3":
        live.set_exposure(long_exposure_for(48, extra_ms=4_000))
    elif cause == "short_a3":
        live.set_exposure(1_000_000)
    elif cause == "c1":
        live.c1(3_000)
    else:
        assert live.control(0x40, 0xBF, 0x03, 0xF0, b"").ok
        live.run_ms(2)
    assert live.freezes(m)[-1][1] is not None, "the freeze has ended"
    assert live.d2().remaining_us == 0


def _first_falls_after(dev, m, t, n):
    return [tf for tf, _, _ in dev.fv_falls_since(m) if tf > t][:n]


@pytest.mark.slow
@pytest.mark.requires("d1")
def test_entering_long_mode_skips_one_marker(live):
    live.set_clock(2)
    m = live.mark()
    live.set_exposure(long_exposure_for(48, extra_ms=200))
    t_cmd = live.bench.now_us()
    live.run_until_freezes(m, 1)
    live.run_ms(100)
    falls = _first_falls_after(live, m, t_cmd, 2)
    assert len(falls) == 2
    assert not live.marked(m, falls[0]), "the first frame start after entering long mode has no marker"
    assert live.marked(m, falls[1])


@pytest.mark.slow
@pytest.mark.requires("d1")
def test_leaving_long_mode(live):
    live.set_clock(2)
    m = live.mark()
    live.set_exposure(long_exposure_for(48, extra_ms=200))
    live.run_until_freezes(m, 1)
    m2 = live.mark()
    live.set_exposure(1_000_000)
    t_cmd = live.bench.now_us()
    assert live.sensor_writes(m2["writes"])[-1] == (0x3012, exposure_lines(1_000_000, mhz=48))
    assert live.d3().long_mode == 0
    assert live.cpucs & 0x02
    live.run_ms(12_000)
    assert not live.freezes(m2), "no freeze after leaving long mode"
    falls = _first_falls_after(live, m2, t_cmd, 3)
    assert len(falls) == 3
    assert not live.marked(m2, falls[0]), "the first frame start after leaving long mode has no marker"
    assert live.marked(m2, falls[1]) and live.marked(m2, falls[2])


@pytest.mark.slow
@pytest.mark.requires("d1")
def test_leaving_long_mode_writes_zero_first(live):
    """Leaving long mode writes 0x3012 = 0, then the new value (copied from QHY;
    spec: Clock freeze)."""
    live.set_clock(2)
    m = live.mark()
    live.set_exposure(long_exposure_for(48, extra_ms=200))
    live.run_until_freezes(m, 1)
    m2 = live.mark()
    live.set_exposure(1_000_000)
    assert live.sensor_writes(m2["writes"]) == [(0x3012, 0), (0x3012, exposure_lines(1_000_000, mhz=48))]


@pytest.mark.slow
@pytest.mark.requires("d1")
def test_long_to_long_change(live):
    """Changing one long exposure to another rewrites 0x3012 = 65,000, ends the freeze
    in progress and skips the next marker (spec: Exposure, E > T)."""
    live.set_clock(2)
    m = live.mark()
    live.set_exposure(long_exposure_for(48, extra_ms=500))
    live.run_until_frozen(m)
    live.run_ms(100)
    m2 = live.mark()
    t_cmd = live.bench.now_us()
    live.set_exposure(long_exposure_for(48, extra_ms=800))
    assert live.sensor_writes(m2["writes"]) == [(0x3012, 65000)]
    fr = live.freezes(m)[-1]
    assert fr[1] is not None and fr[1] - t_cmd < 5_000, "the freeze in progress ends"
    assert live.d3().long_mode == 1
    live.run_ms(16_000)
    falls = _first_falls_after(live, m2, t_cmd, 2)
    assert len(falls) == 2
    assert not live.marked(m2, falls[0]) and live.marked(m2, falls[1])


@pytest.mark.requires("d1")
@pytest.mark.deviates(["qhy-android"], QHY_THRESHOLD)
@pytest.mark.parametrize("mhz,n", [(12, 0), (24, 1), (48, 2)])
def test_d3_effective_exposure_includes_freeze(live, mhz, n):
    """D3 bytes 18-21 report 65,000 x L / f + N x 1,000: the exposure including the
    freeze, within 0.5 ms of E."""
    live.set_clock(n)
    e = long_exposure_for(mhz, extra_ms=2_345) + 400
    live.set_exposure(e)
    t = threshold_us(mhz=mhz)
    assert live.d3().effective_us == int(t + freeze_ticks(e, mhz=mhz) * 1000)


@pytest.mark.requires("d1")
def test_short_exposure_change_does_not_skip(live):
    m = live.mark()
    live.set_exposure(50_000)
    t_cmd = live.bench.now_us()
    live.run_ms(500)
    falls = _first_falls_after(live, m, t_cmd, 2)
    assert len(falls) == 2
    assert all(live.marked(m, t) for t in falls)


# --- BD / C1: the desktop driver's freeze ------------------------------------------------

@pytest.fixture
def desktop(device):
    device.desktop_connect()
    return device


@pytest.mark.requires("desktop")
@pytest.mark.parametrize("req", [0xBD, 0xC1])
def test_c1_sets_freeze_length(desktop, req):
    """At boot the clock is 48 MHz. The host sends the freeze length in ticks (ms)."""
    m = desktop.mark()
    desktop.c1(300, req)
    for t_off, t_on in desktop.run_until_freezes(m, 3, limit_ms=5_000, step_ms=100):
        assert abs((t_on - t_off) - 300_000) <= TICK_TOL_US
    assert not desktop.sensor_writes(m["writes"]), "C1 never writes the sensor"


@pytest.mark.requires("desktop")
@pytest.mark.parametrize("n", [
    pytest.param(0, id="12MHz", marks=pytest.mark.deviates(
        ["qhy-android", "qhy-2015"], "QHY reloads timer 0 by hand, so its ticks run about 1% long at 12 MHz")),
    pytest.param(1, id="24MHz"), pytest.param(2, id="48MHz")])
def test_c8_then_c1(desktop, n):
    """C8 sets the clock and a matching 1 ms tick."""
    m = desktop.mark()
    desktop.c8(n)
    assert desktop.cpucs & 0x1A == {0: 0x02, 1: 0x0A, 2: 0x12}[n]
    desktop.c1(250)
    for t_off, t_on in desktop.run_until_freezes(m, 2, limit_ms=8_000, step_ms=100):
        assert abs((t_on - t_off) - 250_000) <= TICK_TOL_US
    assert not desktop.sensor_writes(m["writes"]), "C8 and C1 never write the sensor"


@pytest.mark.requires("desktop")
def test_c9_same_as_c8(desktop):
    desktop.c8(0, req=0xC9)
    assert desktop.cpucs & 0x1A == 0x02


@pytest.mark.requires("desktop")
@pytest.mark.parametrize("val", [3, 0x10, 0xFF])
def test_c8_other_values_do_nothing(desktop, val):
    m = desktop.mark()
    desktop.c8(val)
    assert desktop.cpucs & 0x1A == 0x12
    assert not desktop.cpucs_since(m)


@pytest.mark.requires("desktop")
def test_c1_zero_turns_long_mode_off(desktop):
    m = desktop.mark()
    desktop.c1(200)
    desktop.run_until_freezes(m, 1, limit_ms=3_000, step_ms=50)
    desktop.c1(0)
    m2 = desktop.mark()
    desktop.run_ms(1_000)
    assert not desktop.freezes(m2)
    assert desktop.cpucs & 0x02


@pytest.mark.requires("desktop")
def test_c1_skips_one_marker(desktop):
    m = desktop.mark()
    desktop.c1(100)
    t_cmd = desktop.bench.now_us()
    desktop.run_ms(1_000)
    falls = _first_falls_after(desktop, m, t_cmd, 2)
    assert len(falls) == 2
    assert not desktop.marked(m, falls[0])
    assert desktop.marked(m, falls[1])


@pytest.mark.requires("desktop")
def test_c1_ends_freeze_in_progress(desktop):
    m = desktop.mark()
    desktop.c1(2_000)
    t_off = desktop.run_until_frozen(m, limit_ms=3_000)
    desktop.run_ms(100)
    desktop.c1(2_000)
    fr = desktop.freezes(m)[0]
    assert fr[1] is not None and fr[1] - t_off < 200_000


@pytest.mark.requires("desktop")
def test_bf_ends_freeze(desktop):
    m = desktop.mark()
    desktop.c1(2_000)
    t_off = desktop.run_until_frozen(m, limit_ms=3_000)
    desktop.run_ms(100)
    r = desktop.control(0x40, 0xBF, 0x03, 0xF0, b"")
    assert r.ok
    desktop.run_ms(2)
    fr = desktop.freezes(m)[0]
    assert fr[1] is not None and fr[1] - t_off < 200_000
    assert [desktop.pin("D", b) for b in (4, 5, 6, 7)] == [1, 1, 1, 1], "then acts as C0"


# --- C8 and D1 together --------------------------------------------------------------------

@pytest.mark.requires("d1", "desktop")
@pytest.mark.deviates(["qhy-android"], "QHY's C8 does not update status byte 0 or the D1 line time")
def test_c8_updates_d1_clock(live):
    m = live.mark()
    live.c8(0)
    assert not live.sensor_writes(m["writes"]), "C8 never writes the sensor"
    assert live.d2().clock_mhz == 12
    live.set_exposure(1_000_000)
    assert live.sensor_writes(m["writes"]) == [(0x3012, exposure_lines(1_000_000, mhz=12))]


@pytest.mark.requires("d1", "desktop")
@pytest.mark.deviates(["qhy-android"], QHY_TICK)
def test_tick_is_1ms_after_a0(live):
    """After A0 the clock is 24 MHz; the tick must still be 1 ms."""
    m = live.mark()
    live.c1(250)
    for t_off, t_on in live.run_until_freezes(m, 2, limit_ms=5_000, step_ms=100):
        assert abs((t_on - t_off) - 250_000) <= TICK_TOL_US


@pytest.mark.requires("d1", "desktop")
def test_tick_after_a0_then_c8(live):
    m = live.mark()
    live.c8(1)
    live.c1(250)
    for t_off, t_on in live.run_until_freezes(m, 2, limit_ms=5_000, step_ms=100):
        assert abs((t_on - t_off) - 250_000) <= TICK_TOL_US
