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


@pytest.mark.deviates(["qhy-android", "qhy-2015"],
                       "QHY's full-speed configuration descriptor sits at an odd address, and SUDPTR "
                       "ignores bit 0 (TRM 15), so it comes out one byte early. Seen on hardware "
                       "on 2026-12-08 in the 2015 build's other-speed descriptor")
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


def test_suspend_stops_the_oscillator(device):
    """Right after boot, too: suspend stops the oscillator; resume brings the device back."""
    b = device.bench
    b.suspend()
    assert b.oscillator_stopped, "no suspend within 5 ms of the suspend interrupt"
    b.resume()
    assert not b.oscillator_stopped
    assert device.control(0x80, 8, 0, 0, 1).ok


@pytest.mark.requires("d1")
def test_suspend_stops_the_oscillator_and_the_sensor(live):
    """USB suspend while streaming (TRM 6.2). The FX2 flags suspend after 3 ms of an idle
    bus, which is also what it sees when the cable is pulled. The firmware must then stop the
    oscillator (SUSPEND, then PCON.0), which stops CLKOUT and with it the sensor: a
    bus-powered device has to be down to suspend current within 10 ms of the bus going idle
    (USB 2.0, 7.2.3). QHY's firmware does it 15 us after the interrupt. When the bus
    resumes, streaming carries on. On the real camera, short unplugs failed while ours did
    not suspend, and QHY's firmware came back from the same unplug
    (hw/INCIDENT-2026-12-08.md)."""
    b = live.bench
    live.run_ms(300)
    b.suspend()                                    # SUSP, then 5 ms
    assert b.oscillator_stopped, "no suspend within 5 ms of the suspend interrupt"
    m = live.mark()
    live.run_ms(1000)
    assert len(b.sensor_frames) == m["frames"], "the sensor kept running: CLKOUT did not stop"
    assert not live.markers_since(m)
    b.resume()
    assert not b.oscillator_stopped
    m = live.mark()
    live.run_ms(600)
    assert [f for f in live.frames(m) if f.complete], "no frames after resume"
    assert live.control(0x80, 8, 0, 0, 1).ok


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


# --- Firmware Load (0xA0) ------------------------------------------------------------
# The USB core answers 0xA0 itself, whatever RENUM is ("always handled by the FX2,
# regardless of the state of the RENUM bit", TRM 3.8); firmware never sees it. Found on
# real hardware on 2026-12-08 (hw/INCIDENT-2026-12-08.md): an earlier version of this
# suite expected the firmware to answer it and hand the camera back to the loader.

def test_cpu_reset_halts_the_firmware_without_disconnecting(device):
    """Writing 1 to CPUCS holds the CPU in reset (TRM 7.4). The camera keeps its address
    and RENUM and stays on the bus, and nothing answers vendor requests any more: it does
    not go back to the stock loader."""
    b = device.bench
    assert device.vout(LOADER_REQUEST, CPUCS_ADDR, 0, b"\x01").ok
    assert b.cpu_in_reset
    device.run_ms(50)
    assert b.disconnect_count == 1 and b.usb_connected and b.renum
    assert device.vin(0xC2, 0, 0, 10, timeout_ms=200).status == "timeout"


def test_firmware_load_reads_and_writes_ram_while_running(device):
    """RAM reads and writes go through the core, not the firmware."""
    assert device.vin(LOADER_REQUEST, 0x0000, 0, 1).data == b"\x02", "the reset vector's LJMP"
    assert device.vout(LOADER_REQUEST, 0xE1F0, 0, b"\x5a\xa5").ok
    assert device.vin(LOADER_REQUEST, 0xE1F0, 0, 2).data == b"\x5a\xa5"
    assert not device.bench.cpu_in_reset
