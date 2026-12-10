"""The MIDI starter (starter/README.md) on the bench.

The starter is a C2-boot program for the camera's boot EEPROM. These tests boot the bench
from the EEPROM image mkc2.py builds for a stock camera and check that it

* fits the 256-byte EEPROM and leaves EEPROM 0x10-0x27 (model, GUID) as they were,
* enumerates as a class-compliant USB MIDI device that keeps QHY's ID,
* discards what the EP2 buffers hold at power-on instead of taking it for firmware,
* takes the firmware under test as MIDI pitch-bend messages, then starts it on a go
  message that carries a check of what arrived, and not on anything else: macOS sends an
  empty SysEx to every new MIDI device, and other apps may send clock or other messages,
* still lets a host load firmware with the FX2's own 0xA0 request, as the Android app does.

The starter is assembled from starter/starter.asm (sdas8051 and sdld, which come with SDCC).
"""
from __future__ import annotations

import shutil
import struct
import subprocess
import sys

import pytest

import fx2bench as F
from pm import ROOT, LOADER_REQUEST, CPUCS_ADDR, Status

sys.path.insert(0, str(ROOT / "starter"))
import mkc2  # noqa: E402

STARTER_BASE = 0x3E00
STOCK = F.default_eeprom()          # QHY's header (C0, 1618:0940), model, GUID; 0xFF elsewhere
MACOS_HELLO = bytes([0x06, 0xF0, 0xF7, 0x00])   # what macOS sends a new MIDI device (2026-12-10)


def assemble(tmp_path_factory, name: str, symbol: str | None = None) -> str:
    """starter/starter.asm assembled, with symbol (PARK or PARKSOF) set to 1 as the Makefile
    does it, or build/<name>.ihx if it is newer than the source."""
    src = ROOT / "starter" / "starter.asm"
    built = ROOT / "build" / (name + ".ihx")
    if built.exists() and built.stat().st_mtime >= src.stat().st_mtime:
        return built.read_text()
    if not (shutil.which("sdas8051") and shutil.which("sdld")):
        pytest.skip("sdas8051/sdld (SDCC) not installed and build/%s.ihx not built" % name)
    text = src.read_text()
    if symbol:
        assert text.count("\n%s = 0 " % symbol) == 1
        text = text.replace("\n%s = 0 " % symbol, "\n%s = 1 " % symbol)
    d = tmp_path_factory.mktemp(name)
    (d / (name + ".asm")).write_text(text)
    subprocess.run(["sdas8051", "-plosgff", str(d / (name + ".rel")), str(d / (name + ".asm"))],
                   check=True, capture_output=True)
    subprocess.run(["sdld", "-i", str(d / (name + ".ihx")), str(d / (name + ".rel"))], check=True,
                   capture_output=True)
    return (d / (name + ".ihx")).read_text()


@pytest.fixture(scope="session")
def starter_ihx(tmp_path_factory):
    return assemble(tmp_path_factory, "starter")


@pytest.fixture(scope="session")
def park_ihx(tmp_path_factory):
    return assemble(tmp_path_factory, "starter-park", "PARK")


@pytest.fixture(scope="session")
def parksof_ihx(tmp_path_factory):
    return assemble(tmp_path_factory, "starter-parksof", "PARKSOF")


@pytest.fixture(scope="session")
def parkvec_ihx(tmp_path_factory):
    return assemble(tmp_path_factory, "starter-parkvec", "PARKVEC")


@pytest.fixture(scope="session")
def parkboth_ihx(tmp_path_factory):
    """PARKSOF and PARKVEC together. Built here (assemble sets one symbol) unless fresh."""
    built = ROOT / "build" / "starter-parkboth.ihx"
    src = ROOT / "starter" / "starter.asm"
    if built.exists() and built.stat().st_mtime >= src.stat().st_mtime:
        return built.read_text()
    if not (shutil.which("sdas8051") and shutil.which("sdld")):
        pytest.skip("sdas8051/sdld (SDCC) not installed and build/starter-parkboth.ihx not built")
    text = src.read_text().replace("\nPARKSOF = 0 ", "\nPARKSOF = 1 ").replace("\nPARKVEC = 0 ", "\nPARKVEC = 1 ")
    d = tmp_path_factory.mktemp("parkboth")
    (d / "p.asm").write_text(text)
    subprocess.run(["sdas8051", "-plosgff", str(d / "p.rel"), str(d / "p.asm")], check=True, capture_output=True)
    subprocess.run(["sdld", "-i", str(d / "p.ihx"), str(d / "p.rel")], check=True, capture_output=True)
    return (d / "p.ihx").read_text()


@pytest.fixture(scope="session")
def image(starter_ihx):
    return mkc2.build(starter_ihx, STOCK)


def boot(image, seed=1) -> F.Bench:
    """Power on with the starter in the EEPROM and let the host enumerate it."""
    b = F.Bench.c2_boot(image, seed=seed)
    b.bus_reset()
    b.enumerate()
    return b


def firmware_bytes(path) -> bytes:
    mem = F.load_hex(path)
    top = max(mem) + 1
    assert top <= STARTER_BASE, "the firmware would overwrite the starter while it loads"
    return bytes(mem.get(a, 0) for a in range(top))


def usb_midi(messages) -> bytes:
    """MIDI channel messages as USB-MIDI events: CIN = the status's high nibble."""
    return b"".join(bytes([m[0] >> 4, *m]) for m in messages)


def midi_stream(data: bytes) -> bytes:
    """One USB-MIDI pitch-bend event per byte: CIN 0xE, status E0, bits 0-6, bit 7."""
    return usb_midi(mkc2.midi_messages(data)[:-1])


def go_event(data: bytes, s2: int | None = None) -> bytes:
    """The go message for data as sent: a channel-16 pitch bend carrying the check s2."""
    if s2 is None:
        s2 = mkc2.check_sums(data)[1]
    return bytes([0x0E, 0xEF, s2 & 0x7F, s2 >> 7])


def started(b: F.Bench, since: int, timeout_ms=200) -> bool:
    return b.run_until(lambda: b.disconnect_count > since, timeout_ms)


def send_midi(b: F.Bench, stream: bytes, sizes=(512,)) -> int:
    """Send the stream as bulk OUT packets of the given sizes, in turn. Returns the count."""
    i = k = 0
    while i < len(stream):
        n = sizes[k % len(sizes)]
        assert b.ep2_out(stream[i:i + n], timeout_ms=50), "EP2 stopped taking packets at byte %d" % i
        i += n
        k += 1
    assert b.run_until(lambda: b.L.fx2_get(b.m, 21) == 0, 50), "the CPU did not take the last packet"
    return k


def wait_renumerated(b: F.Bench, since: int, timeout_ms=3000) -> bool:
    return b.run_until(lambda: b.disconnect_count > since and b.usb_connected and b.configured,
                       timeout_ms)


def descriptors(blob: bytes):
    i = 0
    while i < len(blob):
        n = blob[i]
        assert n >= 2, "zero-length descriptor at %d" % i
        yield blob[i:i + n]
        i += n


# --- the image -----------------------------------------------------------------

def test_image_fits_the_eeprom_and_keeps_model_and_guid(image):
    assert len(image) <= 256
    assert image[0] == 0xC2
    assert image[1:7] == STOCK[1:7], "the header keeps QHY's VID/PID/DID"
    assert image[0x10:0x28] == STOCK[0x10:0x28], "EEPROM 0x10-0x27 must not move"
    mem = F.c2_image(image)
    assert sorted(a for a in mem if a < STARTER_BASE) == [0, 1, 2], "only the reset vector below the starter"
    assert max(mem) < 0x4000


def test_image_builder_refuses_what_it_should_not_write(starter_ihx):
    with pytest.raises(ValueError):
        mkc2.build(starter_ihx, b"\xFF" * 256)            # not a C0/C2 EEPROM
    with pytest.raises(ValueError):
        mkc2.build(starter_ihx, STOCK, size=128)          # does not fit a 128-byte EEPROM
    other = bytearray(STOCK)
    other[3:5] = b"\x41\x09"                              # another product ID
    with pytest.raises(ValueError):
        mkc2.build(starter_ihx, bytes(other))


# --- enumeration -----------------------------------------------------------------

def test_enumerates_as_usb_midi_with_qhy_id(image):
    b = boot(image)
    d = b.descriptors
    dev = d["device"]
    assert len(dev) == 18
    bcd_usb, cls, maxp0, vid, pid, ncfg = (struct.unpack_from("<H", dev, 2)[0], dev[4], dev[7],
                                           *struct.unpack_from("<HH", dev, 8), dev[17])
    assert (vid, pid) == (0x1618, 0x0940)
    assert bcd_usb == 0x0200 and cls == 0 and maxp0 == 64 and ncfg == 1
    cfg = d["config"]
    assert struct.unpack_from("<H", cfg, 2)[0] == len(cfg)
    assert b.configured

    ds = list(descriptors(cfg))
    ifaces = [x for x in ds if x[1] == 4]
    assert [(x[2], x[5], x[6]) for x in ifaces] == [(0, 1, 1), (1, 1, 3)], \
        "Audio Control interface 0 and MIDI Streaming interface 1 (USB MIDI 1.0, 4.1)"
    ac_header = next(x for x in ds if x[1] == 0x24 and x[2] == 1 and x is ds[ds.index(ifaces[0]) + 1])
    assert ac_header[7] == 1 and ac_header[8] == 1, "the AC header names the streaming interface"
    eps = [x for x in ds if x[1] == 5]
    assert len(eps) == 1
    ep = eps[0]
    assert ep[2] == 0x02 and ep[3] & 3 == 2 and struct.unpack_from("<H", ep, 4)[0] == 512, \
        "EP2 OUT, bulk, 512 bytes (high speed)"
    jacks = [x for x in ds if x[1] == 0x24 and x[2] == 2]
    assert [(j[3], j[4]) for j in jacks] == [(1, 1)], "one embedded MIDI IN jack, ID 1"
    cs_ep = ds[ds.index(ep) + 1]
    assert cs_ep[1] == 0x25 and cs_ep[3] == 1 and cs_ep[4] == 1, "EP2 feeds jack 1"
    ms_header = ds[ds.index(ifaces[1]) + 1]
    assert ms_header[1] == 0x24 and ms_header[2] == 1
    assert struct.unpack_from("<H", ms_header, 5)[0] == sum(
        len(x) for x in ds[ds.index(ifaces[1]) + 1:]), "MS header total length"


def test_standard_requests(image):
    b = boot(image)
    for rt in (0x80, 0x82):
        assert b.control(rt, 0, 0, 0x02 if rt == 0x82 else 0, 2).status == "stall", \
            "GET_STATUS is stalled: no room for it, and macOS does not send it"
    assert b.control(0x80, 8, 0, 0, 1).status == "stall", "GET_CONFIGURATION too"
    assert b.control(0x01, 11, 0, 1).ok, "SET_INTERFACE(1, 0)"
    assert b.control(0x02, 1, 0, 0x02).ok, "CLEAR_FEATURE(ENDPOINT_HALT)"
    for dtype in (3, 6, 15):                      # strings (none), qualifier, BOS
        assert b.get_descriptor(dtype, 0, 64, 0x0409 if dtype == 3 else 0).status == "stall"


def test_power_on_buffers_are_not_taken_for_firmware(image):
    for seed in (1, 2, 3):
        b = F.Bench.c2_boot(image, seed=seed)
        before = bytes(b.x[a] for a in range(3, 0x200))
        b.bus_reset()
        b.enumerate()
        b.run_ms(20)
        assert b.L.fx2_get(b.m, 21) == 0 and b.L.fx2_get(b.m, 22) == 2, "both EP2 buffers armed for the host"
        assert b.ep2_out_bad_releases == 0
        assert bytes(b.x[a] for a in range(3, 0x200)) == before, "nothing written below the starter"
        assert b.L.fx2_pc(b.m) >= STARTER_BASE, "still in the starter"


# --- loading over MIDI -------------------------------------------------------------

@pytest.mark.parametrize("sizes", [(512,), (4, 508, 64, 256, 260, 124)], ids=["full", "mixed"])
def test_midi_load_starts_the_firmware(image, firmware, profile, sizes):
    b = boot(image)
    fw = firmware_bytes(firmware)
    t0 = b.now_us()
    send_midi(b, midi_stream(fw), sizes)
    load_ms = (b.now_us() - t0) / 1000
    assert bytes(b.x[a] for a in range(len(fw))) == fw, "RAM holds the firmware"
    assert b.L.fx2_pc(b.m) >= STARTER_BASE, "nothing runs before the go message"
    dc = b.disconnect_count
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, dc), "the firmware did not re-enumerate"
    dev = b.descriptors["device"]
    assert struct.unpack_from("<HH", dev, 8) == (profile.vid, profile.pid)
    assert b.ep2_out_bad_releases == 0
    assert load_ms < 1000, "%d bytes took %.0f ms of emulated time" % (len(fw), load_ms)


@pytest.mark.requires("d1")
def test_midi_loaded_firmware_reads_the_kept_eeprom_bytes(image, firmware):
    b = boot(image)
    fw = firmware_bytes(firmware)
    send_midi(b, midi_stream(fw))
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, 0)
    r = b.control(0xC0, 0xD2, 0, 0, 64)
    assert r.ok and len(r.data) == 64
    s = Status(r.data)
    assert s.eeprom_model == tuple(STOCK[0x10:0x12]) and s.guid == STOCK[0x18:0x28]


def test_ignores_what_macos_and_other_apps_send(image, firmware, profile):
    """macOS sends an empty SysEx (06 F0 F7 00) to a new MIDI device right after
    SET_CONFIGURATION (seen with diag.c on a camera, 2026-12-10). The old starter took it
    for its go message. Nothing but the checked go may start the firmware."""
    b = boot(image)
    strays = [MACOS_HELLO, bytes([0x0F, 0xF8, 0, 0]), bytes([0x0F, 0xFE, 0, 0]),
              bytes([0x09, 0x90, 0x3C, 0x7F]), bytes([0x0B, 0xB0, 0x7B, 0x00]),
              bytes([0x0E, 0xE1, 0x01, 0x02]), bytes([0x04, 0xF0, 0x7E, 0x7F]),
              bytes([0x07, 0x09, 0x01, 0xF7]), bytes([0x05, 0xF7, 0, 0])]
    assert b.ep2_out(MACOS_HELLO)
    b.run_ms(5)
    assert b.disconnect_count == 0 and b.L.fx2_pc(b.m) >= STARTER_BASE
    fw = firmware_bytes(firmware)
    data = midi_stream(fw)
    mixed = bytearray()
    for i in range(0, len(data), 4):
        mixed += data[i:i + 4]
        if i // 4 % 1500 == 7:
            mixed += strays[(i // 4 // 1500) % len(strays)]
    mixed += b"".join(strays)
    send_midi(b, bytes(mixed), (512, 64, 4, 260))
    b.run_ms(5)
    assert b.disconnect_count == 0, "a stray message started the firmware"
    assert bytes(b.x[a] for a in range(len(fw))) == fw, "strays changed what was loaded"
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, 0)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


def test_a_go_whose_check_does_not_match_is_ignored(image, firmware, profile):
    b = boot(image)
    fw = firmware_bytes(firmware)
    send_midi(b, midi_stream(fw))
    s2 = mkc2.check_sums(fw)[1]
    for wrong in ((s2 + 1) & 0xFF, s2 ^ 0x80):
        assert b.ep2_out(go_event(fw, wrong))
        assert not started(b, 0), "started on a wrong check value"
    assert b.ep2_out(go_event(fw)), "the right one still works"
    assert wait_renumerated(b, 0)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


@pytest.mark.parametrize("damage", ["drop a zero", "repeat a byte", "swap two bytes"])
def test_the_check_catches_lost_and_reordered_bytes(image, firmware, damage):
    fw = firmware_bytes(firmware)
    got = bytearray(fw)
    if damage == "drop a zero":
        del got[next(i for i in range(1000, len(fw)) if fw[i] == 0)]
    elif damage == "repeat a byte":
        got.insert(5000, got[5000])
    else:
        i = next(i for i in range(2000, len(fw)) if fw[i] != fw[i + 1])
        got[i], got[i + 1] = got[i + 1], got[i]
    b = boot(image)
    send_midi(b, midi_stream(bytes(got)))
    assert b.ep2_out(go_event(fw))                # the check of what the app meant to send
    assert not started(b, 0), "started damaged firmware"


# --- the FX2's own firmware load, while the starter runs -------------------------------

def android_blocks(path, max_block=1024):
    """The firmware in contiguous blocks of at most 1 KB, as PoleFaster's IntelHex.parse."""
    mem = F.load_hex(path)
    blocks: list[list] = []
    for a in sorted(mem):
        if blocks and a == blocks[-1][0] + len(blocks[-1][1]) and len(blocks[-1][1]) < max_block:
            blocks[-1][1].append(mem[a])
        else:
            blocks.append([a, bytearray([mem[a]])])
    return blocks


def test_android_load_sequence_over_the_running_starter(image, firmware, profile):
    """PoleFaster: 0xA0 CPUCS=1, the blocks, CPUCS=0, without claiming an interface."""
    b = boot(image)
    dc = b.disconnect_count
    assert b.control(0x40, LOADER_REQUEST, CPUCS_ADDR, 0, b"\x01").ok
    for addr, data in android_blocks(firmware):
        assert b.control(0x40, LOADER_REQUEST, addr, 0, bytes(data)).ok
    b.control(0x40, LOADER_REQUEST, CPUCS_ADDR, 0, b"\x00")
    assert wait_renumerated(b, dc), "the firmware did not re-enumerate"
    dev = b.descriptors["device"]
    assert struct.unpack_from("<HH", dev, 8) == (profile.vid, profile.pid)


# --- trying it on a camera without writing the EEPROM -------------------------------------

def ram_run(ihx: str) -> tuple[F.Bench, dict]:
    """What hw/starter_try.py load does: the starter by 0xA0 into a stock camera's RAM."""
    b = F.Bench(mkc2.ram_image(ihx), eeprom=STOCK)
    for a in range(0xF000, 0xF400):
        b.x[a] = (a * 37) & 0xFF                  # undefined at power-on
    b.x[0xE690], b.x[0xE691] = 0x02, 0x00
    b.L.fx2_setv(b.m, 20, 1)                      # EP2 OUT, both buffers the CPU's
    return b, b.power_on()


def test_ram_run_brings_up_the_starter(starter_ihx, firmware, profile):
    """mkc2 --ram-hex: a stock camera gets the starter by 0xA0 into RAM; on release the
    shim sets RENUM and reconnects, and the starter then works as after a C2 boot."""
    b, d = ram_run(starter_ihx)
    assert struct.unpack_from("<HH", d["device"], 8) == (0x1618, 0x0940)
    assert [x[5:7] for x in descriptors(d["config"]) if x[1] == 4] == [b"\x01\x01", b"\x01\x03"]
    fw = firmware_bytes(firmware)
    send_midi(b, midi_stream(fw))
    assert bytes(b.x[a] for a in range(len(fw))) == fw
    dc = b.disconnect_count
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, dc)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


# --- PARK = 1: hand USB back to the chip on suspend (RAM only for now) --------------------

def is_midi(d: dict) -> bool:
    return [x[5:7] for x in descriptors(d["config"]) if x[1] == 4] == [b"\x01\x01", b"\x01\x03"]


def load_over_0xa0(b: F.Bench, firmware) -> bool:
    """A Mac or PoleFaster loading OpenPole into a stock camera: CPUCS=1, blocks, CPUCS=0."""
    dc = b.disconnect_count
    assert b.control(0x40, LOADER_REQUEST, CPUCS_ADDR, 0, b"\x01").ok
    for addr, data in android_blocks(firmware):
        assert b.control(0x40, LOADER_REQUEST, addr, 0, bytes(data)).ok
    b.control(0x40, LOADER_REQUEST, CPUCS_ADDR, 0, b"\x00")
    return wait_renumerated(b, dc)


def test_the_eeprom_starter_does_not_park(starter_ihx):
    """PARK is off in the EEPROM build: a suspend leaves it a MIDI device."""
    b, d = ram_run(starter_ihx)
    b.suspend()
    assert b.renum and not b.oscillator_stopped
    b.resume()
    b.bus_reset()
    assert is_midi(b.enumerate())


def test_park_hands_usb_back_to_the_chip_on_suspend(park_ihx, firmware, profile):
    """The bus goes quiet after high-speed enumeration (suspend, or a pulled cable): the
    starter clears RENUM, so the chip's own USB device answers the next enumeration as on a
    stock camera (vendor class, QHY's ID) and a host can load OpenPole with 0xA0."""
    b, d = ram_run(park_ihx)
    assert is_midi(d)
    assert struct.unpack_from("<HH", d["device"], 8) == (0x1618, 0x0940)
    b.suspend()
    assert not b.renum, "RENUM still set 7 ms after the suspend interrupt"
    assert not b.oscillator_stopped, "the chip's USB device needs the clock"
    assert b.x[0xE680] & 0x0B == 0, "USBCS should be all clear: RENUM, DISCON, NOSYNSOF"
    b.run_ms(50)
    b.resume()
    b.bus_reset()                                 # the cable back in
    dev = b.enumerate()["device"]
    assert struct.unpack_from("<HH", dev, 8) == (0x1618, 0x0940)
    assert dev[4:7] == b"\xff\xff\xff", "not the chip's own (vendor class) device"
    assert load_over_0xa0(b, firmware), "OpenPole did not come up after a 0xA0 load"
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


def test_park_ignores_a_suspend_before_high_speed_enumeration(park_ihx, firmware, profile):
    """The bus is idle at power-on until the host resets it, so SUSP comes before the
    high-speed handshake: the starter must clear it and stay, or it would park on it later."""
    b, d = ram_run(park_ihx)
    b.L.fx2_setv(b.m, 4, 0)                       # not (yet) high speed: HSM = 0
    b.suspend()
    assert b.renum, "parked on a suspend before high-speed enumeration"
    b.resume()
    b.L.fx2_setv(b.m, 4, 1)                       # HSM = 1 again, as after the handshake
    b.run_ms(20)
    assert b.renum, "parked later on a stale suspend"
    fw = firmware_bytes(firmware)
    send_midi(b, midi_stream(fw))
    dc = b.disconnect_count
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, dc)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


# --- PARKSOF = 1: hand USB back to the chip when the SOFs stop (RAM only for now) ----------

def pull_cable(b: F.Bench, us: float) -> float | None:
    """Disconnect (no more SOFs) and run up to us microseconds; when RENUM went to 0."""
    t0 = b.now_us()
    b.L.fx2_setv(b.m, 3, 0)
    ok = b.run_until(lambda: not b.renum, us / 1000, poll_us=10)
    return b.now_us() - t0 if ok else None


def test_parksof_hands_usb_back_within_half_a_millisecond_of_the_last_sof(parksof_ihx, firmware, profile):
    b, d = ram_run(parksof_ihx)
    assert is_midi(d)
    b.run_ms(50)
    assert b.renum, "parked with the host there"
    t = pull_cable(b, 2000)
    assert t is not None and t <= 500, "RENUM still set %s us after the cable went" % t
    assert not b.oscillator_stopped and b.x[0xE680] & 0x0B == 0
    b.L.fx2_setv(b.m, 3, 1)                       # the cable back in
    b.bus_reset()
    dev = b.enumerate()["device"]
    assert dev[4:7] == b"\xff\xff\xff" and struct.unpack_from("<HH", dev, 8) == (0x1618, 0x0940)
    assert load_over_0xa0(b, firmware), "OpenPole did not come up after a 0xA0 load"
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


def test_parksof_loads_and_starts_the_firmware_with_the_host_there(parksof_ihx, firmware, profile):
    b, d = ram_run(parksof_ihx)
    fw = firmware_bytes(firmware)
    send_midi(b, midi_stream(fw), sizes=(4, 508, 64, 256, 260, 124))
    assert b.renum
    dc = b.disconnect_count
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, dc)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


def test_parksof_is_not_armed_before_the_host_configures_it(parksof_ihx):
    """Before its first host-to-device request (SET_CONFIGURATION) a host may reset the bus
    again (no SOFs for 10 ms or more), and stale SOF flags may be there from before: it
    must not park then."""
    b = F.Bench(mkc2.ram_image(parksof_ihx), eeprom=STOCK)
    b.L.fx2_setv(b.m, 20, 1)
    b.x[0xE65D] |= 0x02                           # a SOF flag left from before the load
    b.auto_enumerate = False
    assert b.run_until(lambda: b.disconnect_count > 0 and b.usb_connected and b.renum, 3000)
    b.L.fx2_setv(b.m, 10, 1)                      # no SOFs for 20 ms: a slow bus reset
    b.run_ms(20)
    b.L.fx2_setv(b.m, 10, 0)
    assert b.get_descriptor(1, 0, 64).ok
    b.L.fx2_setv(b.m, 10, 1)                      # and another, after the first request
    b.run_ms(20)
    b.L.fx2_setv(b.m, 10, 0)
    assert b.renum, "parked before the host configured it"
    assert is_midi(b.enumerate())
    b.run_ms(20)
    assert b.renum


# --- PARKVEC = 1: a restart at 0x0000 parks (RAM only for now) ----------------------------

def restart_cpu(b: F.Bench):
    """The CPU starts again at 0x0000 with RAM as it is (what a short unplug seems to do)."""
    b.L.fx2_setv(b.m, 14, 1)
    b.run_us(10)
    b.L.fx2_setv(b.m, 14, 0)


def test_parkvec_points_the_reset_vector_at_a_park(parkvec_ihx, firmware, profile):
    b, d = ram_run(parkvec_ihx)
    assert is_midi(d)
    assert b.x[0] == 0x02 and (b.x[1], b.x[2]) != (mkc2.SHIM_BASE >> 8, mkc2.SHIM_BASE & 0xFF)
    assert [b.x[mkc2.SHIM_BASE + i] for i in range(3)] == [b.x[i] for i in range(3)], \
        "the shim should jump to the park too"
    b.run_ms(20)
    assert b.renum
    restart_cpu(b)
    assert b.run_until(lambda: not b.renum, 1), "a restart at 0x0000 did not clear RENUM"
    assert b.usb_connected and b.x[0xE680] & 0x0B == 0
    b.bus_reset()                                 # the cable back in
    dev = b.enumerate()["device"]
    assert dev[4:7] == b"\xff\xff\xff" and struct.unpack_from("<HH", dev, 8) == (0x1618, 0x0940)
    assert load_over_0xa0(b, firmware), "OpenPole did not come up after a 0xA0 load"
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


def test_parkvec_still_loads_and_starts_the_firmware(parkvec_ihx, firmware, profile):
    b, d = ram_run(parkvec_ihx)
    fw = firmware_bytes(firmware)
    send_midi(b, midi_stream(fw), sizes=(4, 508, 64, 256, 260, 124))
    assert bytes(b.x[a] for a in range(len(fw))) == fw, "the firmware's own vector should replace the park's"
    dc = b.disconnect_count
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, dc)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


def test_without_parkvec_a_restart_runs_the_shim_again(starter_ihx):
    """Why PARKVEC: in the RAM test a restart at 0x0000 runs the shim, which sets RENUM
    and reconnects, whatever the starter did before."""
    b, d = ram_run(starter_ihx)
    dc = b.disconnect_count
    restart_cpu(b)
    assert b.run_until(lambda: b.disconnect_count > dc, 100)
    assert b.renum


def test_parkboth_parks_on_the_cable_and_on_a_restart(parkboth_ihx, firmware, profile):
    """PARKSOF and PARKVEC together: the SOFs stopping parks it, and a restart after that
    parks it again instead of reaching the shim."""
    b, d = ram_run(parkboth_ihx)
    assert is_midi(d)
    b.run_ms(20)
    assert b.renum
    assert [b.x[mkc2.SHIM_BASE + i] for i in range(3)] == [b.x[i] for i in range(3)]
    t = pull_cable(b, 2000)
    assert t is not None and t <= 500
    restart_cpu(b)
    b.run_ms(100)
    assert not b.renum and b.disconnect_count == 1, "a restart turned RENUM on or reconnected"
    b.L.fx2_setv(b.m, 3, 1)
    b.bus_reset()
    dev = b.enumerate()["device"]
    assert dev[4:7] == b"\xff\xff\xff"
    assert load_over_0xa0(b, firmware)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)


def test_parkboth_still_loads_and_starts_the_firmware(parkboth_ihx, firmware, profile):
    b, d = ram_run(parkboth_ihx)
    fw = firmware_bytes(firmware)
    send_midi(b, midi_stream(fw), sizes=(4, 508, 64, 256, 260, 124))
    dc = b.disconnect_count
    assert b.ep2_out(go_event(fw))
    assert wait_renumerated(b, dc)
    assert struct.unpack_from("<HH", b.descriptors["device"], 8) == (profile.vid, profile.pid)
