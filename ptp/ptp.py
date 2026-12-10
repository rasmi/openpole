"""PTP (ISO 15740) containers and datasets, for the test firmware (ptp/ptptest.c) and its
bench tests. All values are little-endian."""
from __future__ import annotations

import struct

COMMAND, DATA, RESPONSE, EVENT = 1, 2, 3, 4

OP = {"GetDeviceInfo": 0x1001, "OpenSession": 0x1002, "CloseSession": 0x1003,
      "GetStorageIDs": 0x1004, "GetStorageInfo": 0x1005, "GetObjectHandles": 0x1007,
      "SetDevicePropValue": 0x1016, "TestFrame": 0x9001, "GetLog": 0x9002}
RC = {0x2001: "OK", 0x2003: "SessionNotOpen", 0x2005: "OperationNotSupported",
      0x2008: "InvalidStorageID", 0x201D: "InvalidParameter", 0x201E: "SessionAlreadyOpen"}
FRAME_BYTES = 1280 * 960


def command(code: int, tid: int, *params: int) -> bytes:
    return struct.pack("<IHHI", 12 + 4 * len(params), COMMAND, code, tid) + \
        b"".join(struct.pack("<I", p) for p in params)


def data(code: int, tid: int, payload: bytes) -> bytes:
    return struct.pack("<IHHI", 12 + len(payload), DATA, code, tid) + payload


def header(buf: bytes) -> tuple[int, int, int, int]:
    """(length, type, code, transaction ID) of the container at the start of buf."""
    return struct.unpack_from("<IHHI", buf)


def response(buf: bytes) -> tuple[int, int, list[int]]:
    """(code, transaction ID, parameters) of a response container."""
    length, kind, code, tid = header(buf)
    if kind != RESPONSE or length != len(buf):
        raise ValueError("not a response container: %s" % buf[:16].hex(" "))
    return code, tid, list(struct.unpack_from("<%dI" % ((length - 12) // 4), buf, 12))


def _string(b: bytes, i: int) -> tuple[str, int]:
    n = b[i]
    if n == 0:
        return "", i + 1
    s = b[i + 1:i + 1 + 2 * n].decode("utf-16-le")
    if not s.endswith("\0"):
        raise ValueError("PTP string without its terminating zero")
    return s[:-1], i + 1 + 2 * n


def _array16(b: bytes, i: int) -> tuple[list[int], int]:
    (n,) = struct.unpack_from("<I", b, i)
    return list(struct.unpack_from("<%dH" % n, b, i + 4)), i + 4 + 2 * n


def device_info(b: bytes) -> dict:
    """The DeviceInfo dataset (ISO 15740 5.5.1)."""
    out = {}
    out["standard_version"], out["vendor_extension_id"], out["vendor_extension_version"] = \
        struct.unpack_from("<HIH", b)
    i = 8
    out["vendor_extension_desc"], i = _string(b, i)
    (out["functional_mode"],) = struct.unpack_from("<H", b, i)
    i += 2
    for k in ("operations", "events", "device_properties", "capture_formats", "image_formats"):
        out[k], i = _array16(b, i)
    for k in ("manufacturer", "model", "device_version", "serial_number"):
        out[k], i = _string(b, i)
    if i != len(b):
        raise ValueError("%d bytes after the DeviceInfo dataset" % (len(b) - i))
    return out


def test_frame_errors(payload_packets: list[bytes]) -> list[int]:
    """Packets of a TestFrame data phase whose counter is wrong. payload_packets are the
    USB packets as sent: packet 0 starts with the 12-byte container header, and each
    packet k carries k as a little-endian 4-byte number right after it (packet 0) or at
    its start."""
    bad = []
    for k, p in enumerate(payload_packets):
        off = 12 if k == 0 else 0
        if len(p) >= off + 4 and struct.unpack_from("<I", p, off)[0] != k:
            bad.append(k)
    return bad
