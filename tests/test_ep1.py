"""EP1 channel and the 2015 EP1 single-shot path (spec: EP1 channel; Single-shot mode,
"EP1 single-shot (2015 behavior)" and "Interaction with the D1 path")."""
import pytest

from pm import be

pytestmark = pytest.mark.requires("ep1")

QHY_DELAY = "QHY's 2015 build times the hold with busy loops that stretch while interrupts are serviced"


def remaining(d):
    assert d is not None and len(d) == 8 and d[:4] == bytes(4), d
    return int.from_bytes(d[4:], "big")


def test_first_read_is_zero_length(device):
    assert device.ep1_read() == b""
    assert device.ep1_read() == bytes(8)


def test_reads_keep_coming(device):
    device.ep1_read()
    for _ in range(5):
        assert device.ep1_read() == bytes(8)


@pytest.mark.parametrize("cmd", [0x00, 0x01, 0x13, 0x20, 0xFE])
def test_other_commands_ignored(device, cmd):
    m = device.mark()
    assert device.ep1(cmd, 1, 2, 3, 4)
    device.run_ms(5)
    assert not device.cpucs_since(m)
    assert not device.bench.ifconfig_log[m["ifc"]:]
    assert not device.sensor.writes
    assert device.pin("A", 3) == 1


# --- the 2015 EP1 single-shot path ------------------------------------------------------------

@pytest.fixture
def desktop(device):
    device.ep1_read()                 # take the zero-length packet armed at boot
    device.desktop_connect()
    return device


def ep1_shot(dev, e_ms, arm=True):
    assert dev.ep1(0x10, *be(e_ms, 4))
    dev.run_ms(2)
    if arm:
        assert dev.ep1(0x11)
        dev.run_ms(2)
    m = dev.mark()
    t0 = dev.bench.now_us()
    assert dev.ep1(0x12)
    return m, t0


pytest_2015 = pytest.mark.requires("ep1-2015")


@pytest_2015
def test_11_arms(desktop):
    m = desktop.mark()
    assert desktop.ep1(0x11)
    desktop.run_ms(2)
    assert desktop.ifconfig == 0x40
    assert [v for _, v in desktop.bench.fiforeset_log[m["fiforeset"]:]][:3] == [0x80, 0x02, 0x00]
    assert desktop.pin("A", 3) == 1
    assert desktop.cpucs & 0x02
    assert not desktop.sensor_writes(m["writes"])
    m2 = desktop.mark()
    desktop.run_ms(400)
    assert desktop.fv_falls_since(m2) and not desktop.markers_since(m2), "frame interrupt off"


@pytest_2015
@pytest.mark.parametrize("arm", [True, False], ids=["armed", "unarmed"])
def test_12_sequence(desktop, arm):
    m, t0 = ep1_shot(desktop, 250, arm)
    t_off, t_on = desktop.run_until_freezes(m, 1, limit_ms=2_000, step_ms=50)[0]
    fall = [t for t, _, _ in desktop.fv_falls_since(m) if t > t0][0]
    assert abs((t_off - fall) - 5_000) <= 1_000, "CLKOUT off 5 ms after the first PA0 fall"
    if arm:   # unarmed, the frame interrupt is still on and toggles PA3 itself
        assert desktop.pin("A", 3, t_off - 500) == 0, "PA3 cleared at the trigger"
    stops = [t for t, v in desktop.bench.ifconfig_log[m["ifc"]:] if v == 0x40 and t > t_off]
    assert stops and abs(stops[0] - t_on) < 1_000, "FIFO stopped as the clock comes back"
    desktop.run_ms(600)
    marks = [e.t_us for e in desktop.markers_since(m) if e.t_us > t_off]
    if arm:
        assert marks and marks[0] - t_on < 1_000, "the latched PA0 edge fires at once"
    full = [f for f in desktop.frames(m) if f.complete and f.marker_t_us > t_on + 1_000]
    assert len(full) >= 3, "the camera keeps streaming marked frames afterwards"


@pytest_2015
def test_12_when_pa0_already_low(desktop):
    """The trigger checks PA0's level: if PA0 is already low between frames, the 5 ms
    wait starts at once instead of at the next frame start (spec: EP1 single-shot)."""
    assert desktop.ep1(0x10, *be(250, 4))
    desktop.run_ms(2)
    assert desktop.ep1(0x11)
    desktop.run_ms(2)
    n = len(desktop.bench.fv_falls)
    while len(desktop.bench.fv_falls) == n:
        desktop.bench.run_us(100)
    desktop.bench.run_us(200)          # inside the gap after a frame start
    m = desktop.mark()
    t0 = desktop.bench.now_us()
    assert desktop.ep1(0x12)
    t_off = desktop.run_until_frozen(m, limit_ms=200, step_ms=0.5)
    assert abs((t_off - t0) - 5_000) <= 1_000
    assert not [t for t, _, _ in desktop.fv_falls_since(m) if t < t_off]


@pytest_2015
@pytest.mark.parametrize("e,steps", [(250, [250, 150, 50]), (101, [101, 1])])
def test_hold_steps_reported(desktop, e, steps):
    m, t0 = ep1_shot(desktop, e)
    seen = []
    for _ in range(30):
        desktop.run_ms(20)
        seen.append(remaining(desktop.ep1_read()))
    vals = [v for i, v in enumerate(seen) if v != 0 and (i == 0 or v != seen[i - 1])]
    assert vals == steps, seen
    assert seen[-1] == steps[-1], "the last remainder is kept"


@pytest_2015
@pytest.mark.parametrize("c8", [None, 0, 1], ids=["48MHz", "12MHz", "24MHz"])
@pytest.mark.parametrize("e", [101, 250, 1_000])
@pytest.mark.deviates(["qhy-2015"], QHY_DELAY)
def test_hold_length(desktop, c8, e):
    if c8 is not None:
        desktop.c8(c8)
    m, t0 = ep1_shot(desktop, e)
    t_off, t_on = desktop.run_until_freezes(m, 1, limit_ms=3_000, step_ms=50)[0]
    assert abs((t_on - t_off) - e * 1000) <= 1_000, f"held {t_on - t_off:.0f} us"


@pytest_2015
def test_ff_ends_after_current_step(desktop):
    m, t0 = ep1_shot(desktop, 1_000)
    t_off = desktop.run_until_frozen(m, limit_ms=1_000, step_ms=5)
    desktop.run_ms(150)
    t_ff = desktop.bench.now_us()
    assert desktop.ep1(0xFF)
    t_on = desktop.run_until_freezes(m, 1, limit_ms=1_000, step_ms=5)[0][1]
    assert t_on - t_ff <= 102_000
    assert t_on - t_off < 400_000


@pytest_2015
def test_ff_when_idle_sets_reported_value(desktop):
    assert desktop.ep1(0xFF)
    desktop.run_ms(2)
    desktop.ep1_read()
    assert remaining(desktop.ep1_read()) == 100
    assert not desktop.freezes(desktop.mark())


@pytest_2015
def test_12_ignored_during_hold(desktop):
    m, t0 = ep1_shot(desktop, 400)
    desktop.run_until_frozen(m, limit_ms=1_000, step_ms=5)
    desktop.run_ms(100)
    assert desktop.ep1(0x12)
    desktop.run_ms(1_500)
    assert len(desktop.freezes(m)) == 1


# --- interaction with D1 (our own rules; no QHY build has both) ------------------------------------

both = pytest.mark.requires("d1", "ep1-2015")


@both
def test_10_does_not_change_d1_exposure(device):
    device.connect_like_app()
    device.set_exposure(40_000)
    assert device.ep1(0x10, *be(777, 4))
    device.run_ms(2)
    assert device.d2().exposure_us == 40_000


@both
def test_d1_a3_does_not_change_ep1_exposure(device):
    device.ep1_read()
    device.connect_like_app()
    assert device.ep1(0x10, *be(150, 4))
    device.run_ms(2)
    device.set_exposure(2_000_000)
    m = device.mark()
    assert device.ep1(0x12)
    t_off, t_on = device.run_until_freezes(m, 1, limit_ms=2_000, step_ms=20)[0]
    assert abs((t_on - t_off) - 150_000) <= 1_000


@both
def test_ep1_12_ignored_during_d1_hold(device):
    device.init(1, 1, 1, settle_ms=400)
    device.set_exposure(2_000_000)
    m = device.mark()
    device.a6(0x00)
    device.run_until_frozen(m, limit_ms=2_000)
    device.run_ms(100)
    assert device.ep1(0x12)
    device.run_ms(3_000)
    assert len(device.freezes(m)) == 1
    assert len(device.markers_since(m)) == 2


@both
def test_d1_trigger_ignored_during_ep1_hold(device):
    device.ep1_read()
    device.init(1, 1, 1, settle_ms=400)
    m, t0 = ep1_shot(device, 500, arm=False)
    device.run_until_frozen(m, limit_ms=2_000)
    m2 = device.mark()
    device.a6(0x00)
    device.run_ms(1_500)
    assert len(device.freezes(m)) == 1
    assert not device.sensor_writes(m2["writes"])
