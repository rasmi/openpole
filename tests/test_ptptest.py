"""The PTP test firmware (ptp/ptptest.c) on the bench.

Loaded into RAM like OpenPole, it must enumerate as a USB still-image (PTP) camera and
answer the operations a PTP host such as ImageCaptureCore sends, with the transaction ID
of each command, then send TestFrame data phases of any size, packet counters intact.
"""
from __future__ import annotations

import shutil
import struct
import subprocess
import sys

import pytest

import fx2bench as F
from pm import ROOT

sys.path.insert(0, str(ROOT / "ptp"))
import ptp as P  # noqa: E402


@pytest.fixture(scope="session")
def ptptest_hex():
    src = ROOT / "ptp" / "ptptest.c"
    built = ROOT / "build" / "ptptest.hex"
    if built.exists() and built.stat().st_mtime >= src.stat().st_mtime:
        return built
    if not shutil.which("sdcc"):
        pytest.skip("sdcc not installed and build/ptptest.hex not built")
    subprocess.run(["make", "-C", str(ROOT), "build/ptptest.hex"], check=True,
                   capture_output=True)
    return built


class Host:
    """A PTP initiator on the bench: commands to EP2 OUT, data and responses from EP6 IN."""

    def __init__(self, hexfile):
        self.b = F.Bench(hexfile)
        self.b.L.fx2_setv(self.b.m, 20, 1)      # EP2 OUT modelled, both buffers the CPU's
        self.d = self.b.power_on()
        self.tid = 0

    def send(self, buf: bytes):
        for i in range(0, len(buf), 512):
            assert self.b.ep2_out(buf[i:i + 512]), "EP2 OUT not armed"
        if len(buf) % 512 == 0:
            assert self.b.ep2_out(b""), "EP2 OUT not armed"

    def run(self, code: int, *params: int, out: bytes | None = None, timeout_ms: float = 2000):
        """One transaction: (data packets, response code, response parameters)."""
        self.tid += 1
        mark = len(self.b.ep6_in)
        self.send(P.command(code, self.tid, *params))
        if out is not None:
            self.send(P.data(code, self.tid, out))

        def responded():
            return any(len(p) >= 12 and P.header(p)[1] == P.RESPONSE for p in self.b.ep6_in[mark:])
        assert self.b.run_until(responded, timeout_ms), "no response to 0x%04X" % code
        pk = self.b.ep6_in[mark:]
        rcode, rtid, params = P.response(pk[-1])
        assert rtid == self.tid
        data = pk[:-1]
        if data:
            length, kind, dcode, dtid = P.header(data[0])
            assert (kind, dcode, dtid) == (P.DATA, code, self.tid)
            assert length == sum(len(p) for p in data)
            assert all(len(p) == 512 for p in data[:-1])
        return data, rcode, params

    def payload(self, data: list[bytes]) -> bytes:
        return b"".join(data)[12:]


@pytest.fixture
def host(ptptest_hex):
    return Host(ptptest_hex)


def descriptors(cfg: bytes) -> list[bytes]:
    out, i = [], 0
    while i < len(cfg):
        out.append(cfg[i:i + cfg[i]])
        i += cfg[i]
    return out


def test_enumerates_as_a_still_image_camera(host):
    dev, cfg = host.d["device"], host.d["config"]
    assert struct.unpack_from("<HH", dev, 8) == (0x1209, 0x0001)
    assert dev[4] == 0                                   # class per interface
    iface = [x for x in descriptors(cfg) if x[1] == 4]
    assert [x[4:8] for x in iface] == [bytes([3, 6, 1, 1])]   # 3 endpoints, still image, PTP
    eps = {x[2]: (x[3], x[4] | x[5] << 8) for x in descriptors(cfg) if x[1] == 5}
    assert eps == {0x02: (2, 512), 0x86: (2, 512), 0x81: (3, 64)}
    assert host.d["product"][2:].decode("utf-16-le") == "PoleMaster PTP test"
    assert host.b.configured


def test_device_info(host):
    data, rc, _ = host.run(P.OP["GetDeviceInfo"])
    assert rc == 0x2001
    info = P.device_info(host.payload(data))
    assert info["standard_version"] == 100
    assert info["operations"] == [0x1001, 0x1002, 0x1003, 0x1004, 0x1005, 0x1007, 0x9001, 0x9002]
    assert (info["manufacturer"], info["model"], info["serial_number"]) == \
        ("OpenPole", "PoleMaster PTP test", "PTPTEST1")


def test_sessions(host):
    assert host.run(P.OP["GetStorageIDs"])[1] == 0x2003          # no session yet
    assert host.run(P.OP["TestFrame"], 100)[1] == 0x2003
    assert host.run(P.OP["OpenSession"], 0)[1] == 0x201D
    assert host.run(P.OP["OpenSession"], 7)[1] == 0x2001
    assert host.run(P.OP["OpenSession"], 8)[1:] == (0x201E, [7])
    assert host.run(P.OP["CloseSession"])[1] == 0x2001
    assert host.run(P.OP["CloseSession"])[1] == 0x2003


def test_no_storage_and_no_objects(host):
    host.run(P.OP["OpenSession"], 1)
    for op in ("GetStorageIDs", "GetObjectHandles"):
        data, rc, _ = host.run(P.OP[op], 0xFFFFFFFF)
        assert rc == 0x2001 and host.payload(data) == b"\x00\x00\x00\x00"
    assert host.run(P.OP["GetStorageInfo"], 0x00010001)[1] == 0x2008


def test_unknown_operations_and_their_data_are_refused_and_dropped(host):
    host.run(P.OP["OpenSession"], 1)
    assert host.run(0x1014, 0x5001)[1] == 0x2005                     # GetDevicePropDesc
    # SetDevicePropValue sends a data phase after the command: it must be dropped,
    # whether it fits one packet or not, and the next command answered.
    assert host.run(P.OP["SetDevicePropValue"], 0x5001, out=b"\x01\x02")[1] == 0x2005
    assert host.run(P.OP["SetDevicePropValue"], 0x5001, out=bytes(range(256)) * 7)[1] == 0x2005
    assert host.run(P.OP["SetDevicePropValue"], 0x5001, out=bytes(500))[1] == 0x2005  # 512 + ZLP
    data, rc, _ = host.run(P.OP["GetStorageIDs"])
    assert rc == 0x2001 and host.payload(data) == bytes(4)


@pytest.mark.parametrize("n", [1, 4, 500, 501, 4096, P.FRAME_BYTES])
def test_test_frame(host, n):
    host.run(P.OP["OpenSession"], 1)
    mark = len(host.b.ep6_in)
    data, rc, params = host.run(P.OP["TestFrame"], n)
    assert rc == 0x2001
    zlp = (12 + n) % 512 == 0
    if zlp:
        assert data[-1] == b"" and len(host.b.ep6_in) - mark == len(data) + 1
        data = data[:-1]
    assert sum(len(p) for p in data) == 12 + n
    assert params == [len(data)]
    assert P.test_frame_errors(data) == []


def test_test_frame_default_is_a_full_frame(host):
    host.run(P.OP["OpenSession"], 1)
    data, rc, params = host.run(P.OP["TestFrame"], 0)
    assert rc == 0x2001 and sum(len(p) for p in data) == 12 + P.FRAME_BYTES


def test_class_requests(host):
    r = host.b.control(0xA1, 0x67, 0, 0, 4)                             # Get Device Status
    assert r.ok and r.data == bytes([4, 0, 0x01, 0x20])
    host.run(P.OP["OpenSession"], 1)
    assert host.b.control(0x21, 0x64, 0, 0, struct.pack("<HI", 0x4001, 1)).ok   # Cancel
    assert host.b.control(0x21, 0x66, 0, 0, b"").ok                     # Device Reset
    assert host.run(P.OP["GetStorageIDs"])[1] == 0x2003                 # the session is gone
    assert host.b.control(0xA1, 0x65, 0, 0, 8).status == "stall"       # no extended events


def test_set_configuration_closes_the_session(host):
    host.run(P.OP["OpenSession"], 1)
    assert host.b.control(0x00, 9, 1).ok
    assert host.run(P.OP["GetStorageIDs"])[1] == 0x2003


def test_log(host):
    host.run(P.OP["GetDeviceInfo"])
    host.run(P.OP["OpenSession"], 1)
    host.b.control(0xA1, 0x67, 0, 0, 4)
    data, rc, _ = host.run(P.OP["GetLog"])
    assert rc == 0x2001
    pay = host.payload(data)
    (n,) = struct.unpack_from("<I", pay)
    entries = [pay[4 + 8 * i:12 + 8 * i] for i in range(n)]
    kinds = [(e[0], e[1] | e[2] << 8) for e in entries]
    assert kinds[0] == (4, 1)                                           # SET_CONFIGURATION 1
    assert kinds[-4:] == [(1, 0x1001), (1, 0x1002), (2, 0x67), (1, 0x9002)]
    assert struct.unpack_from("<I", entries[-1], 3)[0] == host.tid       # transaction ID


def test_every_set_configuration_resets_and_arms_ep2(host):
    """On the camera, EP2 armed only before re-enumerating NAKed every packet from the Mac
    (2026-12-10). The firmware now resets the bulk FIFOs and arms EP2 OUT with OUTPKTEND
    SKIP at every SET_CONFIGURATION, which follows every bus reset."""
    host.b.bus_reset()
    host.b.enumerate()
    assert host.b.L.fx2_get(host.b.m, 22) == 2          # both EP2 OUT buffers armed
    assert host.b.L.fx2_get(host.b.m, 23) == 0          # no SKIP without a buffer
    assert [v for _, v in host.b.fiforeset_log[-4:]] == [0x80, 0x82, 0x86, 0x00]
    assert host.run(P.OP["GetDeviceInfo"])[1] == 0x2001
