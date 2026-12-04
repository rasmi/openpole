"""USB identity and standard requests (spec: USB identity)."""
import struct

import pytest

from pm import CPUCS_ADDR, LOADER_REQUEST


def decode_string(d: bytes) -> str:
    assert len(d) >= 2 and d[1] == 3, f"not a string descriptor: {d.hex()}"
    assert d[0] == len(d), "bLength must match the returned length"
    return d[2:].decode("utf-16-le")


def test_firmware_reenumerates(device):
    """After the CPU is released the firmware disconnects and reconnects with RENUM=1."""
    assert device.bench.disconnect_count == 1
    assert device.bench.renum
    assert device.bench.configured


def test_device_descriptor(device, profile):
    d = device.bench.descriptors["device"]
    assert len(d) == 18
    (bLength, bType, bcdUSB, cls, sub, proto, mps, vid, pid, bcdDevice,
     iMan, iProd, iSer, nConf) = struct.unpack("<BBHBBBBHHHBBBB", d)
    assert (bLength, bType) == (18, 1)
    assert bcdUSB == 0x0200
    assert (cls, sub, proto) == (0, 0, 0)
    assert mps == 64
    assert (vid, pid) == (profile.vid, profile.pid)
    assert bcdDevice == 0x0000
    assert (iMan, iProd, iSer) == (1, 2, 0)
    assert nConf == 1


def test_language_ids(device):
    assert device.bench.descriptors["lang"] == bytes([4, 3, 0x09, 0x04])


@pytest.mark.deviates(["qhy-android", "qhy-2015"], "QHY pads both strings with trailing spaces")
def test_strings(device, profile):
    assert decode_string(device.bench.descriptors["manufacturer"]) == profile.manufacturer
    assert decode_string(device.bench.descriptors["product"]) == profile.product


def test_strings_text(device, profile):
    """Checks the profiles themselves: the text before QHY's padding."""
    assert decode_string(device.bench.descriptors["manufacturer"]).rstrip(" ") == profile.manufacturer
    assert decode_string(device.bench.descriptors["product"]).rstrip(" ") == profile.product


def parse_config(cfg: bytes):
    out = []
    i = 0
    while i < len(cfg):
        n = cfg[i]
        assert n >= 2, f"bad descriptor length at {i}: {cfg.hex()}"
        out.append(cfg[i:i + n])
        i += n
    return out


def check_config(cfg: bytes, expect_eps, dtype=2):
    parts = parse_config(cfg)
    c = parts[0]
    assert c[1] == dtype
    total = c[2] | c[3] << 8
    assert total == len(cfg)
    assert c[4] == 1, "one interface"
    assert c[5] == 1, "bConfigurationValue 1"
    assert c[7] & 0xC0 == 0x80, "bus-powered"
    assert c[8] == 0xFA, "500 mA"
    intf = parts[1]
    assert intf[1] == 4
    assert intf[2] == 0 and intf[3] == 0
    assert intf[4] == len(expect_eps)
    assert intf[5] == 0xFF
    eps = [p for p in parts[2:] if p[1] == 5]
    got = [(e[2], e[3] & 3, e[4] | e[5] << 8) for e in eps]
    assert got == expect_eps


HS_EPS = [(0x82, 2, 512), (0x81, 2, 64), (0x01, 2, 64)]
FS_EPS = [(0x82, 2, 64)]


def test_high_speed_configuration(device):
    check_config(device.bench.descriptors["config"], HS_EPS)


@pytest.mark.deviates(["qhy-android", "qhy-2015"],
                       "QHY's framework returns the other-speed configuration with bDescriptorType 2")
def test_other_speed_configuration_at_high_speed(device):
    r = device.bench.get_descriptor(7, 0, 9)
    assert r.ok
    total = r.data[2] | r.data[3] << 8
    r = device.bench.get_descriptor(7, 0, total)
    assert r.ok
    check_config(r.data, FS_EPS, dtype=7)


def test_device_qualifier(device):
    q = device.bench.descriptors["qualifier"]
    assert len(q) == 10
    assert q[0] == 10 and q[1] == 6
    assert q[2] | q[3] << 8 == 0x0200
    assert q[7] == 64
    assert q[8] == 1


def test_descriptor_truncated_to_wlength(device):
    r = device.bench.get_descriptor(2, 0, 9)
    assert r.ok and len(r.data) == 9


def test_full_speed_enumeration(make_device, profile):
    dev = make_device(speed="full")
    d = dev.power_on()
    assert struct.unpack("<HH", d["device"][8:12]) == (profile.vid, profile.pid)
    check_config(d["config"], FS_EPS)


@pytest.mark.deviates(["qhy-android", "qhy-2015"],
                       "QHY's framework returns the other-speed configuration with bDescriptorType 2")
def test_other_speed_configuration_at_full_speed(make_device):
    dev = make_device(speed="full")
    dev.power_on()
    r = dev.bench.get_descriptor(7, 0, 255)
    assert r.ok
    check_config(r.data, HS_EPS, dtype=7)


def test_configuration_requests(device):
    r = device.control(0x80, 8, 0, 0, 1)
    assert r.ok and r.data == b"\x01"
    r = device.control(0x81, 10, 0, 0, 1)
    assert r.ok and r.data == b"\x00"
    assert device.control(0x01, 11, 0, 0).ok


def test_get_status_device(device):
    r = device.control(0x80, 0, 0, 0, 2)
    assert r.ok and len(r.data) == 2
    assert r.data[0] & 1 == 0, "bus-powered"


def test_endpoint_halt_feature(device):
    r = device.control(0x82, 0, 0, 0x82, 2)
    assert r.ok and r.data == b"\x00\x00"
    assert device.control(0x02, 3, 0, 0x82).ok          # SET_FEATURE(ENDPOINT_HALT)
    r = device.control(0x82, 0, 0, 0x82, 2)
    assert r.ok and r.data == b"\x01\x00"
    assert device.control(0x02, 1, 0, 0x82).ok          # CLEAR_FEATURE(ENDPOINT_HALT)
    r = device.control(0x82, 0, 0, 0x82, 2)
    assert r.ok and r.data == b"\x00\x00"


@pytest.mark.parametrize("req", [0xA2, 0xB0, 0xB2, 0xBA, 0xBE, 0xC3, 0xC5, 0xCC, 0xCE, 0xD0, 0xD4, 0xE0, 0xFF])
def test_unknown_vendor_requests_stall(device, req):
    assert device.vin(req, 0, 0, 16).status == "stall"
    assert device.vout(req, 0, 0, b"").status == "stall"


def test_bus_reset_and_suspend(device):
    """The camera survives suspend/resume and a bus reset, and enumerates again."""
    b = device.bench
    b.suspend()
    b.resume()
    assert device.control(0x80, 8, 0, 0, 1).ok
    b.bus_reset()
    d = b.enumerate()
    assert len(d["device"]) == 18
    check_config(d["config"], HS_EPS)


def _returns_to_stock(device):
    b = device.bench
    assert b.run_until(lambda: b.disconnect_count == 2 and b.usb_connected, 3000), "no re-enumeration"
    assert not b.renum, "USB must be handed back to the built-in core (RENUM = 0)"
    r = b.get_descriptor(1, 0, 18)
    assert r.ok and struct.unpack("<HH", r.data[8:12]) == (0x1618, 0x0940)


@pytest.mark.requires("return-to-stock")
def test_return_to_stock(device):
    """The loader's "hold the CPU in reset" request: the camera disconnects and comes back
    as the chip's loader (1618:0940 from the EEPROM header), ready to take firmware again."""
    assert device.vout(LOADER_REQUEST, CPUCS_ADDR, 0, b"\x01").ok, "acknowledged before disconnecting"
    _returns_to_stock(device)
    assert device.control(0x40, LOADER_REQUEST, CPUCS_ADDR, 0, b"\x01").ok, "the loader takes over"


@pytest.mark.requires("return-to-stock")
def test_return_to_stock_while_streaming(make_device):
    dev = make_device()
    dev.power_on()
    if "d1" in dev.profile.features:
        dev.connect_like_app()
    else:
        dev.desktop_connect()
    assert dev.vout(LOADER_REQUEST, CPUCS_ADDR, 0, b"\x01").ok
    _returns_to_stock(dev)


@pytest.mark.parametrize("wValue,data", [(CPUCS_ADDR, b"\x00"), (0x0000, b"\x01"), (0x1000, b"\x01\x02")])
def test_other_loader_writes_stall(device, wValue, data):
    """Only "hold the CPU in reset" is answered; other firmware-load writes stall, as in QHY's builds."""
    b = device.bench
    assert device.vout(LOADER_REQUEST, wValue, 0, data).status == "stall"
    device.run_ms(50)
    assert b.disconnect_count == 1


def test_loader_reads_stall(device):
    assert device.vin(LOADER_REQUEST, CPUCS_ADDR, 0, 1).status == "stall"
