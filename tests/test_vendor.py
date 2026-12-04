"""Vendor requests other than D1/D2/D3 (spec: Control protocol, "Other vendor requests")."""
import pytest

from pm import MARKER, load_init_sequence

pytestmark = pytest.mark.requires("desktop")

SENSOR = 0x10     # 7-bit; 0x20 in the 8-bit form the requests use
EEPROM = 0x50


def i2c_writes(dev, m, addr):
    return [t.data for t in dev.i2c_since(m) if t.addr == addr and not t.read]


# --- B3 -------------------------------------------------------------------------------

def test_boot_state(device):
    """Spec: State after boot."""
    assert device.cpucs & 0x1A == 0x12
    assert device.ifconfig == 0x43
    assert device.bench.x[0xE618] & 0x09 == 0x08
    assert device.bench.x[0xE609] & 0x04
    assert device.pin("A", 1) == 1 and device.pin("A", 3) == 1
    assert [device.pin("D", b) for b in (4, 5, 6, 7)] == [0, 0, 0, 0]
    assert not device.sensor.writes
    assert {t.addr for t in device.bench.i2c_log} == {EEPROM}
    m = device.mark()
    device.run_ms(300)
    assert not device.markers_since(m) and not device.frames(m)


def test_b3_starts_streaming(device):
    for s in load_init_sequence():
        if s["kind"] == "write":
            device.bb(int(s["register"], 16), int(s["value"], 16))
    m = device.mark()
    device.run_ms(300)
    assert not device.markers_since(m), "no markers before B3: the frame interrupt is off at boot"
    m = device.mark()
    assert device.vout(0xB3).ok
    device.run_ms(5)
    assert [v for _, v in device.bench.ifconfig_log[m["ifc"]:]][:1] == [0x40]
    assert [v for _, v in device.bench.fiforeset_log[m["fiforeset"]:]][:3] == [0x80, 0x02, 0x00]
    device.run_ms(600)
    full = [f for f in device.frames(m) if f.complete]
    assert len(full) >= 2
    assert all(f.marker[:4] == MARKER for f in full)


def test_b3_marks_at_once_with_a_partial_first_frame(device):
    """The frame start latched before B3 fires at once: a marker mid-frame, then a
    partial frame, then full frames (spec: B3; kept for compatibility)."""
    for s in load_init_sequence():
        if s["kind"] == "write":
            device.bb(int(s["register"], 16), int(s["value"], 16))
    device.run_ms(300)
    m = device.mark()
    t0 = device.bench.now_us()
    assert device.vout(0xB3).ok
    device.run_ms(400)
    marks = [e.t_us for e in device.markers_since(m)]
    assert marks and marks[0] - t0 < 1_000, "a marker right away"
    falls = [t for t, _, _ in device.fv_falls_since(m)]
    assert marks[0] < falls[0], "before the next frame start"
    frames = device.frames(m)
    assert 0 < frames[0].nbytes < 1280 * 960
    assert all(f.nbytes == 1280 * 960 for f in frames[1:3])


# --- B4 / B5 / B6 / B8 (2015 only) ----------------------------------------------------------

@pytest.mark.requires("2015-requests")
def test_b4_writes_zeros(device):
    """B4 ignores its payload and writes wLength zero bytes to the address in wValue."""
    m = device.mark()
    r = device.vout(0xB4, 0xA1, 0, bytes([0x12, 0x34, 0x56, 0x78]))
    device.run_ms(5)
    assert i2c_writes(device, m, EEPROM) == [[0, 0, 0, 0]]
    # on the EEPROM the first zero is the word address, so offsets 0-2 are cleared
    assert bytes(device.bench.eeprom.mem[:4]) == bytes(3) + bytes([0x40])
    assert r.ok


@pytest.mark.requires("2015-requests")
@pytest.mark.parametrize("n", [1, 2, 8])
def test_b5_reads_8bit_register(device, n):
    m = device.mark()
    r = device.vin(0xB5, 0xA1, 0x10, n)        # bit 0 of the address is ignored
    assert r.ok
    assert r.data == bytes(device.bench.eeprom.mem[0x10:0x10 + n])
    i2c = device.i2c_since(m)
    assert [(t.addr, t.read, t.data if not t.read else len(t.data)) for t in i2c] == \
        [(EEPROM, False, [0x10]), (EEPROM, True, n)]


@pytest.mark.requires("2015-requests")
def test_b6_reads_16bit_register(device):
    m = device.mark()
    r = device.vin(0xB6, 0x20, 0x3000, 2)
    assert r.ok and r.data == bytes([0x24, 0x02])
    i2c = device.i2c_since(m)
    assert (i2c[0].addr, i2c[0].read, i2c[0].data) == (SENSOR, False, [0x30, 0x00])
    assert (i2c[1].addr, i2c[1].read) == (SENSOR, True)


B8_PAYLOAD = bytes(range(0x40, 0x40 + 18))


@pytest.mark.requires("2015-requests")
@pytest.mark.parametrize("action,expect", [
    (0, [[0x40, 0x41, 0x42]]),
    (1, [[0x01] + list(B8_PAYLOAD)]),
    (2, [[0x2B] + list(B8_PAYLOAD[:8])]),
    (3, []),
    (0xFF, []),
])
def test_b8_legacy_block(device, action, expect):
    m = device.mark()
    assert device.vout(0xB8, 0, 0, bytes([action]) + B8_PAYLOAD).ok
    assert i2c_writes(device, m, SENSOR) == expect


# --- B7, B9, BB --------------------------------------------------------------------------

def test_b7_reads_sensor_register(device):
    r = device.vin(0xB7, 0, 0x3000, 2)
    assert r.ok and r.data == bytes([0x24, 0x02])


def test_b7_reads_back_a_write(device):
    device.bb(0x301E, 0x00A8)
    r = device.vin(0xB7, 0, 0x301E, 2)
    assert r.ok and r.data == bytes([0x00, 0xA8])


def test_b9_raw_sensor_write(device):
    m = device.mark()
    assert device.vout(0xB9, 0, 0, bytes([0x30, 0x1E, 0x00, 0x77, 0x88])).ok
    assert i2c_writes(device, m, SENSOR) == [[0x30, 0x1E, 0x00]]


def test_bb_writes_sensor_register(device):
    m = device.mark()
    device.bb(0x301E, 0x00A8)
    assert i2c_writes(device, m, SENSOR) == [[0x30, 0x1E, 0x00, 0xA8]]
    assert device.sensor_writes(m["writes"]) == [(0x301E, 0x00A8)]


def test_bb_multiple_bytes(device):
    m = device.mark()
    assert device.vout(0xBB, 0, 0x3056, bytes([0x00, 0x11, 0x00, 0x22])).ok
    assert i2c_writes(device, m, SENSOR) == [[0x30, 0x56, 0x00, 0x11, 0x00, 0x22]]


# --- C0, BF -------------------------------------------------------------------------------

@pytest.mark.parametrize("req", [0xC0, 0xBF])
@pytest.mark.parametrize("mask,value,expect", [
    (0x01, 0x90, {7: 1, 4: 1, 6: 0, 5: 0}),
    (0x02, 0x60, {6: 1, 5: 1, 7: 0, 4: 0}),
    (0x03, 0xF0, {7: 1, 6: 1, 5: 1, 4: 1}),
    (0x00, 0xF0, {7: 0, 6: 0, 5: 0, 4: 0}),
])
def test_port_d_from_setup_packet(device, req, mask, value, expect):
    assert device.control(0x40, req, mask, value, b"").ok
    device.run_ms(1)
    for bit, lvl in expect.items():
        assert device.pin("D", bit) == lvl, f"PD{bit}"


# --- C2 -----------------------------------------------------------------------------------

@pytest.mark.deviates(["qhy-android"], "the Android build sends FA 0D")
def test_c2_date_bytes(device):
    r = device.vin(0xC2, 0, 0, 16)
    assert r.ok
    assert r.data[:2] == bytes([0xF9, 0x0F])


@pytest.mark.parametrize("wlength,n", [(64, 10), (16, 10), (10, 10), (8, 8), (1, 1)])
def test_c2_length(device, wlength, n):
    r = device.vin(0xC2, 0, 0, wlength)
    assert r.ok and len(r.data) == n


@pytest.mark.parametrize("model,sub", [
    (0x06, 0x00),
    pytest.param(0x55, 0xAA, marks=pytest.mark.deviates(["qhy-android"], "the Android build always reports 6 and 0")),
])
def test_c2_info_block(make_device, model, sub):
    from fx2bench import default_eeprom
    dev = make_device(eeprom=default_eeprom(model=model, submodel=sub))
    dev.power_on()
    d = dev.vin(0xC2, 0, 0, 16).data
    assert d[5] == 1
    assert d[6] == sub
    assert d[7] == 0x20
    assert d[8] == model
    assert d[9] == 0x00
    assert d[2:5] == bytes(3)


def test_c2_full_speed(make_device):
    dev = make_device(speed="full")
    dev.power_on()
    assert dev.vin(0xC2, 0, 0, 16).data[9] == 0xFF


# --- CA / CB -------------------------------------------------------------------------------

@pytest.mark.parametrize("off,n", [(0x00, 8), (0x10, 2), (0x18, 16), (0xF8, 8)])
def test_ca_reads_eeprom(device, off, n):
    r = device.vin(0xCA, 0, off, n)
    assert r.ok and r.data == bytes(device.bench.eeprom.mem[off:off + n])


@pytest.mark.parametrize("off", [0x08, 0x18, 0x40])
def test_cb_writes_eeprom(device, off):
    data = bytes([0x5A, 0xA5, 0x01, 0x02])
    m = device.mark()
    assert device.vout(0xCB, 0, off, data).ok
    device.run_ms(10)
    assert i2c_writes(device, m, EEPROM) == [[off] + list(data)], "one I2C write: offset, then the data"
    assert bytes(device.bench.eeprom.mem[off:off + 4]) == data


@pytest.mark.parametrize("off", [0, 1, 6, 7])
def test_cb_never_writes_boot_header(device, off):
    before = bytes(device.bench.eeprom.mem)
    m = device.mark()
    r = device.vout(0xCB, 0, off, bytes([0x11, 0x22, 0x33, 0x44]))
    device.run_ms(10)
    assert r.ok, "acknowledged"
    assert not i2c_writes(device, m, EEPROM)
    assert bytes(device.bench.eeprom.mem) == before


# --- CD, CF --------------------------------------------------------------------------------

def test_cd_fifo_width(device):
    assert device.vout(0xCD, 0, 0, bytes([1])).ok
    assert device.bench.x[0xE618] & 0x01 == 1
    assert device.vout(0xCD, 0, 0, bytes([0])).ok
    assert device.bench.x[0xE618] & 0x01 == 0


def test_cf_pulses_sensor_reset(device):
    m = device.mark()
    assert device.vout(0xCF).ok
    device.run_ms(2)
    pa1 = device.pin_changes("A", 1, m)
    lows = [t for t, lvl in pa1 if lvl == 0]
    assert lows
    t_high = next(t for t, lvl in pa1 if lvl == 1 and t > lows[0])
    assert t_high - lows[0] < 1000
    assert not device.sensor.writes
