"""hw/eeprom_write.py, which writes a boot-EEPROM image through the helper (starter/helper.c).

The order it writes in, checked without the bench:

* the starter goes in with byte 0 written last, C0 to C2;
* going back to stock writes byte 0 first, C2 to C0, and an update of the starter does both;
* wherever the writing stops, the EEPROM holds the old contents, the new ones, or a C0
  header with the camera's own USB ID (the stock loader), and running it again finishes;
* it refuses images that would change the camera's USB ID or its own bytes at 0x10-0x27,
  set DISCON, or that the chip would not load.

And on the bench, with the helper firmware and the emulated EEPROM:

* the helper comes up from the stock loader, from the running starter by 0xA0 (the
  Android app's way), and from the bare chip, as 04B4:8613 with bcdDevice 0000;
* writing the starter's image leaves an EEPROM that boots the starter, and writing the
  backup from the running starter leaves one that boots as the stock loader.
"""
from __future__ import annotations

import random
import shutil
import struct
import subprocess
import sys

import pytest

import fx2bench as F
from pm import ROOT, LOADER_REQUEST, CPUCS_ADDR

sys.path.insert(0, str(ROOT / "hw"))
sys.path.insert(0, str(ROOT / "starter"))
import eeprom_write as W  # noqa: E402
import mkc2  # noqa: E402
from test_starter import assemble, android_blocks, descriptors, is_midi  # noqa: E402

# A stock camera's EEPROM as read on 2026-12-10: QHY's C0 header, model and GUID at
# 0x10-0x27, zeros to 0x3F, 0xFF after (the real GUID is not in the repository).
STOCK = bytearray(b"\xff" * 256)
STOCK[0:8] = bytes.fromhex("c018164009000000")
STOCK[0x08:0x40] = b"\x00" * 0x38
STOCK[0x10] = 0x06
STOCK[0x18:0x28] = bytes(range(0xA0, 0xB0))
STOCK = bytes(STOCK)


@pytest.fixture(scope="session")
def starter_image(tmp_path_factory):
    return mkc2.build(assemble(tmp_path_factory, "starter"), STOCK)


@pytest.fixture(scope="session")
def helper_hex():
    src = ROOT / "starter" / "helper.c"
    built = ROOT / "build" / "eeprom-helper.hex"
    if built.exists() and built.stat().st_mtime >= src.stat().st_mtime:
        return built
    if not shutil.which("sdcc"):
        pytest.skip("sdcc not installed and build/eeprom-helper.hex not built")
    subprocess.run(["make", "-C", str(ROOT), "build/eeprom-helper.hex"], check=True,
                   capture_output=True)
    return built


def full(image: bytes, over: bytes = STOCK) -> bytes:
    return bytes(image) + bytes(over[len(image):])


# --- the order, without the bench -------------------------------------------------------

def test_the_starter_goes_in_with_byte_0_last(starter_image):
    steps = W.plan(STOCK, W.check(STOCK, starter_image))
    assert steps[-1] == (0, b"\xC2")
    assert all(a > 0 for a, _ in steps[:-1])
    assert all(len(d) <= W.CHUNK for _, d in steps)


def test_going_back_to_stock_writes_byte_0_first(starter_image):
    cur = full(starter_image)
    steps = W.plan(cur, W.check(cur, STOCK))
    assert steps[0] == (0, b"\xC0")
    assert all(a > 0 for a, _ in steps[1:])


def test_an_update_of_the_starter_goes_through_c0(starter_image):
    cur = full(starter_image)
    new = bytearray(cur)
    new[0x40] ^= 0xFF                          # anywhere in the starter's code
    steps = W.plan(cur, W.check(cur, bytes(new)))
    assert steps[0] == (0, b"\xC0") and steps[-1] == (0, b"\xC2")
    assert [a for a, _ in steps[1:-1]] == [0x40]


def test_nothing_to_do(starter_image):
    assert W.plan(STOCK, W.check(STOCK, STOCK)) == []
    cur = full(starter_image)
    assert W.plan(cur, W.check(cur, starter_image)) == []


def test_bytes_past_the_image_are_kept(starter_image):
    assert len(starter_image) == 255
    assert W.check(STOCK, starter_image)[255] == STOCK[255]


class Stops(Exception):
    pass


class FakeEeprom:
    """A 256-byte EEPROM behind the helper's request that stops after `limit` bytes written:
    a pulled cable or a crash, between two byte write cycles."""

    def __init__(self, mem: bytes, limit: int | None = None):
        self.mem = bytearray(mem)
        self.limit = limit
        self.written: list[int] = []

    def ctrl_in(self, req, addr, n):
        assert req == W.REQ_EEPROM
        return bytes(self.mem[addr:addr + n])

    def ctrl_out(self, req, addr, data):
        assert req == W.REQ_EEPROM
        for i, b in enumerate(data):
            if self.limit is not None and len(self.written) >= self.limit:
                raise Stops()
            self.mem[addr + i] = b
            self.written.append(addr + i)

    def link(self):
        return W.Helper(self.ctrl_in, self.ctrl_out)


def boots_safely(state: bytes, before: bytes, target: bytes) -> bool:
    """The old contents, the new ones, or a header the chip boots as the stock loader from."""
    if state in (before, target):
        return True
    return state[0] == 0xC0 and state[1:7] == before[1:7] and state[7] in (0, 1)


@pytest.mark.parametrize("case", ["install", "revert", "update"])
def test_every_stop_leaves_a_camera_that_boots(starter_image, case):
    installed = full(starter_image)
    updated = bytearray(installed)
    updated[0x30:0x38] = bytes(8)
    before, image = {"install": (STOCK, starter_image), "revert": (installed, STOCK),
                     "update": (installed, bytes(updated))}[case]
    target = W.check(before, image)
    total = sum(len(d) for _, d in W.plan(before, target))
    assert total > (5 if case == "update" else 100)
    for k in range(total):
        e = FakeEeprom(before, limit=k)
        with pytest.raises(Stops):
            W.write_image(e.link(), image)
        assert boots_safely(bytes(e.mem), before, target), "unsafe after %d bytes" % k
        e.limit = None
        W.write_image(e.link(), image)          # the same command again finishes
        assert bytes(e.mem) == target


def test_a_bad_read_back_stops_before_byte_0(starter_image):
    """An EEPROM byte that does not take the write: nothing further is written, byte 0 stays C0."""
    class Stuck(FakeEeprom):
        def ctrl_out(self, req, addr, data):
            super().ctrl_out(req, addr, data)
            if addr <= 0x50 < addr + len(data):
                self.mem[0x50] ^= 0x01
    e = Stuck(STOCK)
    with pytest.raises(W.WriteError):
        W.write_image(e.link(), starter_image)
    assert e.mem[0] == 0xC0 and 0 not in e.written


def test_two_reads_that_differ_stop_it():
    class Flaky(FakeEeprom):
        calls = 0

        def ctrl_in(self, req, addr, n):
            self.calls += 1
            out = bytearray(super().ctrl_in(req, addr, n))
            if self.calls == 5:                # the first 64 bytes of the second read
                out[0x10] ^= 0x01
            return bytes(out)
    e = Flaky(STOCK)
    with pytest.raises(W.WriteError, match="differ"):
        W.write_image(e.link(), STOCK)
    assert e.written == []


def refused(current: bytes, image: bytes) -> str:
    with pytest.raises(W.Refused) as e:
        W.check(current, image)
    return str(e.value)


def test_refuses_what_it_should_not_write(starter_image):
    img = bytearray(full(starter_image))
    assert "USB ID" in refused(STOCK, bytes(img[:3]) + b"\x41" + bytes(img[4:]))
    other = bytearray(img)
    other[0x20] ^= 1
    assert "0x10-0x27" in refused(STOCK, bytes(other))
    assert "C0 or C2" in refused(STOCK, b"\xff" + bytes(img[1:]))
    for cfg in (0x40, 0x41, 0x04):
        bad = bytearray(img)
        bad[7] = cfg
        assert "configuration" in refused(STOCK, bytes(bad))
    assert "8 to 256" in refused(STOCK, bytes(257))
    assert "full read" in refused(STOCK[:128], STOCK)
    no_end = bytearray(img)
    no_end[0xFA:0xFF] = b"\xff" * 5
    assert "C2" in refused(STOCK, bytes(no_end))
    too_long = bytearray(img)
    too_long[8] = 0x03                         # record 1 claims 0x3E7 bytes
    assert "past the end" in refused(STOCK, bytes(too_long))


def test_a_header_that_is_neither_c0_nor_c2_can_be_repaired(starter_image):
    """An interrupted write of byte 0 itself: the chip boots with no EEPROM (04B4:8613). The
    USB ID is not checked against a header the chip ignores; the camera's own bytes are."""
    cur = bytearray(full(starter_image))
    cur[0] = 0x5A
    steps = W.plan(bytes(cur), W.check(bytes(cur), STOCK))
    assert steps[-1] == (0, b"\xC0") and all(a > 0 for a, _ in steps[:-1])


def test_checks_c2_records_as_the_bench_loads_them(starter_image):
    recs = W.c2_records(full(starter_image))
    mem = F.c2_image(full(starter_image))
    assert {a + i: b for a, d in recs for i, b in enumerate(d)} == mem


# --- on the bench, with the helper firmware ------------------------------------------------

HELPER_DEVICE = (0x04B4, 0x8613, 0x0000)


def device_id(d: dict) -> tuple[int, int, int]:
    return struct.unpack_from("<HHH", d["device"], 8)


def utf16(s: bytes) -> str:
    return s[2:].decode("utf-16-le")


def bench_link(b: F.Bench) -> W.Helper:
    def ctrl_in(req, addr, n):
        r = b.control(0xC0, req, addr, 0, n, timeout_ms=2000)
        assert r.ok, r.status
        return r.data

    def ctrl_out(req, addr, data):
        r = b.control(0x40, req, addr, 0, data, timeout_ms=5000)
        if not r.ok:
            raise IOError("helper: %s" % r.status)
    return W.Helper(ctrl_in, ctrl_out)


def load_by_a0(b: F.Bench, hexfile) -> None:
    """What pmhw.load_firmware sends: CPUCS=1, the image in 1 KB blocks, CPUCS=0."""
    assert b.control(0x40, LOADER_REQUEST, CPUCS_ADDR, 0, b"\x01").ok
    for addr, data in android_blocks(hexfile):
        assert b.control(0x40, LOADER_REQUEST, addr, 0, bytes(data)).ok
    b.control(0x40, LOADER_REQUEST, CPUCS_ADDR, 0, b"\x00")


def helper_from_stock(helper_hex, eeprom: bytes) -> tuple[F.Bench, dict]:
    """The stock loader (or the bare chip) gets the helper by 0xA0; it re-enumerates."""
    b = F.Bench(F.load_hex(helper_hex), eeprom=eeprom)
    return b, b.power_on()


def written_addresses(b: F.Bench) -> list[int]:
    return [a + i for a, data in b.eeprom.writes for i in range(len(data))]


def test_helper_comes_up_from_the_stock_loader(helper_hex):
    b, d = helper_from_stock(helper_hex, STOCK)
    assert device_id(d) == HELPER_DEVICE
    assert utf16(d["product"]) == W.HELPER_PRODUCT
    assert [x[5] for x in descriptors(d["config"]) if x[1] == 4] == [0xFF]
    assert bench_link(b).read_all() == STOCK
    assert b.eeprom.writes == []


def test_the_starter_written_from_stock_boots_as_the_starter(helper_hex, starter_image):
    b, _ = helper_from_stock(helper_hex, STOCK)
    r = W.write_image(bench_link(b), starter_image)
    target = full(starter_image)
    assert bytes(b.eeprom.mem) == target == r["after"]
    order = written_addresses(b)
    assert order[-1] == 0 and order.count(0) == 1, "byte 0 must be written once, last"
    assert b.eeprom.mem[0] == 0xC2
    s = F.Bench.c2_boot(bytes(b.eeprom.mem))
    s.bus_reset()
    d = s.enumerate()
    assert device_id(d)[:2] == (0x1618, 0x0940) and is_midi(d)


def test_back_to_stock_from_the_running_starter(helper_hex, starter_image):
    """A camera with the starter in its EEPROM: the helper goes in by 0xA0 over the running
    starter, as the Android app's firmware does, and the backup goes back."""
    s = F.Bench.c2_boot(full(starter_image))
    s.bus_reset()
    assert is_midi(s.enumerate())
    dc = s.disconnect_count
    load_by_a0(s, helper_hex)
    assert s.run_until(lambda: s.disconnect_count > dc and s.usb_connected and s.configured, 3000)
    assert device_id(s.descriptors) == HELPER_DEVICE
    W.write_image(bench_link(s), STOCK)
    assert bytes(s.eeprom.mem) == STOCK
    order = written_addresses(s)
    assert order[0] == 0 and order.count(0) == 1, "byte 0 must be written once, first"
    stock = F.Bench({}, eeprom=bytes(s.eeprom.mem))     # the next power-on
    assert struct.unpack_from("<HH", stock.get_descriptor(1, 0, 18).data, 8) == (0x1618, 0x0940)


def test_helper_comes_up_from_the_bare_chip(helper_hex, starter_image):
    """Byte 0 neither C0 nor C2: the chip boots as 04B4:8613 with its own bcdDevice, and the
    helper replaces it with bcdDevice 0000; the backup then repairs the header."""
    cur = bytearray(full(starter_image))
    cur[0] = 0x5A
    b = F.Bench(F.load_hex(helper_hex), eeprom=bytes(cur))
    bare = struct.unpack_from("<HHH", b.get_descriptor(1, 0, 18).data, 8)
    assert bare[:2] == (0x04B4, 0x8613) and bare[2] != 0
    assert device_id(b.power_on()) == HELPER_DEVICE
    W.write_image(bench_link(b), STOCK)
    assert bytes(b.eeprom.mem) == STOCK
    assert written_addresses(b)[-1] == 0


def test_helper_answers_reads_anywhere(helper_hex):
    """Reads at odd addresses and of odd lengths, as the tool's runs make them."""
    rnd = random.Random(3)
    mem = bytes(STOCK[:0x40]) + bytes(rnd.randrange(256) for _ in range(0xC0))
    b, _ = helper_from_stock(helper_hex, mem)
    link = bench_link(b)
    for addr, n in ((0, 1), (1, 7), (0x3F, 2), (0x41, 63), (0xC1, 63), (0xFF, 1)):
        assert link.read(addr, n) == mem[addr:addr + n]
