"""D1 commands A1-AB and the D2/D3 status blocks (spec: Control protocol)."""
import pytest

from pm import be, exposure_lines, line_time_us

pytestmark = pytest.mark.requires("d1")

CPUCS_FOR = {12: 0x02, 24: 0x0A, 48: 0x12}


def writes_after(dev, m):
    return dev.sensor_writes(m["writes"])


# --- D2 / D3 ---------------------------------------------------------------

def test_d2_after_connect(live):
    st = live.d2()
    assert st.clock_mhz == 24
    assert st.remaining_us == 0
    assert st.exposure_us == 20_000
    assert st.date == (17, 10, 13)
    assert st.a5 == 30
    assert st.buffered == 0
    assert (st.width, st.height) == (1280, 960)
    assert st.bpp == 8
    assert st.usb_speed == 2
    e = live.bench.eeprom.mem
    assert st.eeprom_model == (e[0x10], e[0x11])
    assert st.guid == bytes(e[0x18:0x28])
    unused = [i for i in range(64) if i not in st.USED and st.raw[i] != 0]
    assert not unused, f"unused status bytes are not zero: {unused}"


SENSOR_READY = "D2 byte 34 (sensor set up by A0) is our addition; QHY's D2 has 0 there"


@pytest.mark.deviates(["qhy-android"], SENSOR_READY)
@pytest.mark.parametrize("mode", [0, 1, 2])
def test_d2_sensor_ready_after_a0(device, mode):
    """Byte 34 is 0 from boot and 1 once a D1 A0 has set the sensor up, in any mode."""
    assert device.d2().sensor_ready == 0
    device.init(mode, 1, 1)
    assert device.d2().sensor_ready == 1


@pytest.mark.deviates(["qhy-android"], SENSOR_READY)
def test_d2_sensor_ready_through_a_reconnect_without_a0(live):
    """What the app reads when it comes back: A3, A4 and A6 00 leave byte 34 at 1."""
    live.set_exposure(4_000_000)
    live.set_gain(2, 50, 50, 50)
    live.a6(0x00)
    live.run_ms(500)
    assert live.d2().sensor_ready == 1


def test_d2_sensor_ready_cleared_by_a6_66(live):
    """A6 66 pulses the sensor's reset without setting it up again."""
    live.a6(0x66)
    assert live.d2().sensor_ready == 0


def test_d2_full_speed(make_device):
    dev = make_device(speed="full")
    dev.power_on()
    dev.connect_like_app()
    assert dev.d2().usb_speed == 1


@pytest.mark.parametrize("model,sub", [(0x00, 0x00), (0x55, 0xAA), (0xFF, 0xFF)])
def test_d2_reports_raw_eeprom_bytes(make_device, model, sub):
    from fx2bench import default_eeprom
    guid = bytes((i * 37 + 5) & 0xFF for i in range(16))
    dev = make_device(eeprom=default_eeprom(model=model, submodel=sub, guid=guid))
    dev.power_on()
    dev.connect_like_app()
    st = dev.d2()
    assert st.eeprom_model == (model, sub)
    assert st.guid == guid


def test_d3_after_connect(live):
    t = live.d3()
    assert t.cit == 0x0090
    assert t.line_us == 131
    assert t.clock_mhz == 24
    assert t.long_mode == 0
    assert t.effective_us == 0x0090 * 131


# --- A3 exposure ------------------------------------------------------------

TABLE_24 = [(1_000, 0x0001), (10_000, 0x0048), (100_000, 0x02E8), (1_000_000, 0x1DB8), (5_000_000, 0x94C8)]
TABLE_12 = [(1_000, 0x0001), (10_000, 0x0024), (100_000, 0x0174), (1_000_000, 0x0EDC)]


@pytest.mark.parametrize("us,lines", TABLE_24)
def test_a3_exposure_24mhz(live, us, lines):
    m = live.mark()
    live.set_exposure(us)
    assert writes_after(live, m) == [(0x3012, lines)]
    st = live.d2()
    assert st.exposure_us == us
    t = live.d3()
    assert t.cit == lines
    assert t.effective_us == lines * 131


@pytest.mark.parametrize("us,lines", TABLE_12)
def test_a3_exposure_12mhz(live, us, lines):
    live.set_clock(0)
    m = live.mark()
    live.set_exposure(us)
    assert writes_after(live, m) == [(0x3012, lines)]
    assert live.d3().effective_us == lines * 262


@pytest.mark.parametrize("us", [1, 999, 3_149, 3_150, 3_151, 123_456, 7_777_777, 8_515_000])
def test_a3_formula(live, us):
    m = live.mark()
    live.set_exposure(us)
    assert writes_after(live, m) == [(0x3012, exposure_lines(us))]


def test_a3_zero(live):
    m = live.mark()
    live.set_exposure(0)
    assert writes_after(live, m) == [(0x3012, 1)]


def test_a3_measured_exposure(live):
    m = live.mark()
    live.set_exposure(250_000)
    live.run_ms(900)
    frames = [f for f in live.frames(m) if f.complete]
    assert frames
    exp = exposure_lines(250_000) * 3150 / 24
    assert abs(frames[-1].exposure_us - exp) < 200


# --- A1 clock ---------------------------------------------------------------

@pytest.mark.parametrize("n,mhz", [(0, 12), (1, 24), (2, 48), (3, 12), (0xFF, 12)])
def test_a1_sets_clock_and_reapplies_exposure(live, n, mhz):
    live.set_exposure(1_000_000)
    m = live.mark()
    live.set_clock(n)
    assert live.cpucs & 0x1A == CPUCS_FOR[mhz]
    assert writes_after(live, m) == [(0x3012, exposure_lines(1_000_000, mhz=mhz))]
    assert live.d2().clock_mhz == mhz
    t = live.d3()
    assert t.clock_mhz == mhz
    assert t.line_us == line_time_us(3150, mhz)


def test_a1_frame_rate_follows_clock(live):
    live.set_clock(2)
    live.run_ms(300)
    m = live.mark()
    live.run_ms(600)
    ts = [e.t_us for e in live.markers_since(m)]
    assert len(ts) >= 4
    assert abs((ts[-1] - ts[-2]) - 986 * 3150 / 48) < 300


# --- A2 window ----------------------------------------------------------------

def test_a2_window(live):
    m = live.mark()
    live.d1(0xA2, 0x00, *be(640, 2), *be(100, 2), *be(480, 2), *be(50, 2))
    got = writes_after(live, m)
    assert got == [(0x3002, 54), (0x3004, 104), (0x3006, 54 + 479), (0x3008, 104 + 639),
                   (0x300A, 480 + 26), (0x300C, 0x0672), (0x301A, 0x10DC)]
    st = live.d2()
    assert (st.width, st.height) == (640, 480)
    m2 = live.mark()
    live.run_ms(600)
    full = [f for f in live.frames(m2) if f.nbytes == 640 * 480]
    assert full, [f.nbytes for f in live.frames(m2)]


# --- A4 gain -------------------------------------------------------------------

def test_a4_digital_gains(live):
    m = live.mark()
    live.set_gain(2, 0x0011, 0x0022, 0x0033)
    got = dict(writes_after(live, m))
    assert got[0x305A] == 0x0011
    assert got[0x3056] == 0x0022
    assert got[0x305C] == 0x0022
    assert got[0x3058] == 0x0033


QHY_GAIN = "QHY's Android build ORs a div 4 into 0x30B0 (it can't lower it) and overwrites 0x3EE4 with (a mod 4) << 8"


@pytest.mark.deviates(["qhy-android"], QHY_GAIN)
@pytest.mark.parametrize("a", [0, 1, 2, 3, 4, 7, 8, 11, 14, 15])
def test_a4_analog_gain(live, a):
    """Analog gain a sets 0x30B0 bits 5-4 = a div 4 and 0x3EE4 bits 9-8 = a mod 4,
    keeping the other bits, so gain can go down as well as up (spec: Gain). After A0
    the registers hold 0x5330 and 0xD308 (the init values with maximum gain)."""
    live.set_gain(a, 0x40, 0x40, 0x40)
    assert live.sensor.get(0x30B0) == 0x5300 | ((a // 4) << 4)
    assert live.sensor.get(0x3EE4) == 0xD008 | ((a % 4) << 8)


@pytest.mark.deviates(["qhy-android"], QHY_GAIN)
def test_a4_gain_goes_down_and_up(live):
    live.set_gain(0, 0x40, 0x40, 0x40)
    assert live.sensor.get(0x30B0) & 0x0030 == 0
    assert live.sensor.get(0x3EE4) == 0xD008
    live.set_gain(15, 0x40, 0x40, 0x40)
    assert live.sensor.get(0x30B0) & 0x0030 == 0x0030
    assert live.sensor.get(0x3EE4) == 0xD308


# --- A5 line length -------------------------------------------------------------

@pytest.mark.parametrize("n", [0, 30, 40, 100])
def test_a5_line_length(live, n):
    live.set_exposure(1_000_000)
    m = live.mark()
    live.d1(0xA5, n)
    llp = 1650 + 50 * n
    assert writes_after(live, m) == [(0x300C, llp), (0x3012, exposure_lines(1_000_000, llp))]
    assert live.d2().a5 == n
    assert live.d3().line_us == llp // 24


# --- A6 subcommands (mode 0) -------------------------------------------------------

def test_a6_00_restarts_stream(live):
    m = live.mark()
    live.a6(0x00)
    assert [v for _, v in live.bench.ifconfig_log[m["ifc"]:]][:1] == [0x40], "FIFO stopped first"
    assert [v for _, v in live.bench.fiforeset_log[m["fiforeset"]:]][:3] == [0x80, 0x02, 0x00]
    assert not writes_after(live, m)
    live.run_ms(500)
    full = [f for f in live.frames(m) if f.complete]
    assert len(full) >= 2, "streaming resumes at the next frame start"


def test_a6_22_stops_sensor_and_44_restarts(live):
    m = live.mark()
    live.a6(0x22)
    assert (0x301A, live.sensor.get(0x301A)) in writes_after(live, m)
    assert live.sensor.get(0x301A) & 0x0004 == 0
    assert live.sensor.get(0x301A) | 0x0004 == 0x10DC
    live.run_ms(400)
    m2 = live.mark()
    live.run_ms(400)
    assert not live.markers_since(m2), "no frames while the sensor is stopped"
    live.a6(0x44)
    assert live.sensor.get(0x301A) == 0x10DC
    live.run_ms(500)
    assert [f for f in live.frames(m2) if f.complete]


def test_a6_66_pulses_reset(live):
    m = live.mark()
    live.a6(0x66)
    pa1 = live.pin_changes("A", 1, m)
    lows = [t for t, lvl in pa1 if lvl == 0]
    assert lows, "PA1 must pulse low"
    t_high = next(t for t, lvl in pa1 if lvl == 1 and t > lows[0])
    assert t_high - lows[0] < 1000, "a short pulse (a few us)"
    assert not writes_after(live, m), "no re-init"


@pytest.mark.parametrize("sub", [0x01, 0x10, 0x33, 0x55, 0x77, 0xFE])
def test_a6_other_values_ignored(live, sub):
    m = live.mark()
    live.a6(sub)
    live.run_ms(300)
    assert not writes_after(live, m)
    assert live.ifconfig == 0x43
    assert [f for f in live.frames(m) if f.complete]


# --- A7, A8, A9, AA, AB ---------------------------------------------------------------

def test_a7_fifo_width(live):
    live.d1(0xA7, 1)
    assert live.bench.x[0xE618] & 0x01 == 1
    live.d1(0xA7, 0)
    assert live.bench.x[0xE618] & 0x01 == 0


def test_a8_pedestal(live):
    m = live.mark()
    live.d1(0xA8, *be(0x00A8, 2), *be(0x1234, 2), *be(0x5678, 2))
    assert writes_after(live, m) == [(0x301E, 0x00A8)]


@pytest.mark.parametrize("cmd", [0xA9, 0xAA, 0x00, 0x42, 0x9F, 0xAC, 0xFF])
def test_no_action_commands(live, cmd):
    m = live.mark()
    st0 = live.d2()
    live.d1(cmd, 1, 2, 3, 4, 5, 6, 7, 8)
    assert not writes_after(live, m)
    assert live.d2().raw == st0.raw


@pytest.mark.parametrize("mask,value,expect", [
    (0x01, 0x90, {7: 1, 4: 1}), (0x01, 0x00, {7: 0, 4: 0}),
    (0x02, 0x60, {6: 1, 5: 1}), (0x02, 0x00, {6: 0, 5: 0}),
    (0x03, 0xF0, {7: 1, 6: 1, 5: 1, 4: 1}), (0x03, 0x00, {7: 0, 6: 0, 5: 0, 4: 0}),
])
def test_ab_port_d(live, mask, value, expect):
    live.d1(0xAB, 0x03, 0x00 if value else 0xF0)   # start from the opposite levels
    live.d1(0xAB, mask, value)
    for bit, lvl in expect.items():
        assert live.pin("D", bit) == lvl, f"PD{bit}"


def test_ab_mask_leaves_other_pins(live):
    live.d1(0xAB, 0x03, 0xF0)
    live.d1(0xAB, 0x01, 0x00)
    assert (live.pin("D", 7), live.pin("D", 4)) == (0, 0)
    assert (live.pin("D", 6), live.pin("D", 5)) == (1, 1)
