"""Talk to a real PoleMaster over USB from a computer (macOS or Linux).

This is the hardware counterpart of the conformance suite: it loads a firmware
image into the camera's RAM, sends the spec's requests and records what comes back.

Safety rules, enforced here:
- Firmware goes into RAM only, through the FX2's own firmware-load request (0xA0).
  Nothing in this file sends CB (EEPROM write) or B4 (zeroes EEPROM bytes).
- EEPROM and sensor access is read-only (CA, B7), apart from the sensor setup the
  firmware itself performs.

Needs Python 3.10+, libusb 1.0 and the `libusb1` and `intelhex` packages
(`pip install libusb1 intelhex numpy`).
"""
from __future__ import annotations

import struct
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import usb1
from intelhex import IntelHex

STOCK = (0x1618, 0x0940)          # the bare FX2 loader, before any firmware
CYPRESS = (0x04B4, 0x8613)        # the FX2 with no EEPROM at boot
QHY = (0x1618, 0x0941)            # QHY's firmware, either build
OPENPOLE = (0x1209, 0x0001)       # pid.codes test ID, OpenPole's default
MARKER = b"\xAA\x11\xCC\xEE"
FRAME_BYTES = 1280 * 960
CPUCS = 0xE600
FORBIDDEN_REQUESTS = {0xCB, 0xB4}  # EEPROM writes: never sent from here


def be(v: int, n: int) -> bytes:
    return v.to_bytes(n, "big")


# --- device discovery ------------------------------------------------------------

_ctx = None


def context() -> usb1.USBContext:
    global _ctx
    if _ctx is None:
        _ctx = usb1.USBContext()
        _ctx.open()
    return _ctx


def list_ids() -> list[tuple[int, int]]:
    return [(d.getVendorID(), d.getProductID()) for d in context().getDeviceIterator(skip_on_error=True)]


def wait_for(ids: list[tuple[int, int]], timeout_s: float = 8.0) -> tuple[tuple[int, int], float] | None:
    """Wait until a device with one of `ids` is on the bus; returns (id, seconds waited)."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        # A fresh context each time: libusb's cached device list can be stale on macOS.
        with usb1.USBContext() as c:
            for d in c.getDeviceIterator(skip_on_error=True):
                vp = (d.getVendorID(), d.getProductID())
                if vp in ids:
                    return vp, time.monotonic() - t0
        time.sleep(0.05)
    return None


def wait_gone(vp: tuple[int, int], timeout_s: float = 5.0) -> float | None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        with usb1.USBContext() as c:
            if not any((d.getVendorID(), d.getProductID()) == vp for d in c.getDeviceIterator(skip_on_error=True)):
                return time.monotonic() - t0
        time.sleep(0.02)
    return None


# --- firmware load (RAM only) ------------------------------------------------------

def load_firmware(hex_path: str | Path, verify: bool = True, chunk: int = 1024, loader=STOCK) -> dict:
    """Load an Intel HEX image into the camera's RAM through the chip's built-in
    loader and start it. Only talks to a device showing the `loader` ID."""
    ih = IntelHex(str(hex_path))
    segs = ih.segments()
    assert all(b <= 0x4000 for _, b in segs), "image reaches outside the FX2LP's 16 KB RAM"
    h = context().openByVendorIDAndProductID(*loader)
    if h is None:
        raise RuntimeError(f"no device {loader[0]:04x}:{loader[1]:04x} found")
    t0 = time.monotonic()
    h.controlWrite(0x40, 0xA0, CPUCS, 0, b"\x01", timeout=1000)   # hold the 8051 in reset
    nbytes = 0
    for a, b in segs:
        for s in range(a, b, chunk):
            data = ih.tobinstr(start=s, size=min(chunk, b - s))
            h.controlWrite(0x40, 0xA0, s, 0, data, timeout=1000)
            nbytes += len(data)
    if verify:
        # Read back in aligned blocks: on this chip an A0 read that starts at an odd
        # address returns data from one byte earlier (seen on a real unit, 2026-12-08).
        top = segs[-1][1]
        for s in range(0, top, chunk):
            got = bytes(h.controlRead(0xC0, 0xA0, s, 0, min(chunk, top - s), timeout=1000))
            for i, g in enumerate(got):
                a = s + i
                if any(x <= a < y for x, y in segs) and g != ih[a]:
                    raise RuntimeError(f"RAM verify failed at 0x{a:04X}")
    t_load = time.monotonic() - t0
    try:
        h.controlWrite(0x40, 0xA0, CPUCS, 0, b"\x00", timeout=1000)  # release: firmware runs
    except usb1.USBError:
        pass  # the device may drop off the bus before the status stage
    t_release = time.monotonic()
    try:
        h.close()
    except usb1.USBError:
        pass
    return {"bytes": nbytes, "segments": len(segs), "load_s": round(t_load, 3), "released_at": t_release}


# --- frame stream -------------------------------------------------------------------

@dataclass
class Chunk:
    t: float           # host time the transfer completed
    data: bytes
    status: int


@dataclass
class Frame:
    start_t: float     # time of the marker that opened it
    end_t: float       # time of the marker that closed it
    data: bytes
    marker: bytes      # the 5-byte marker packet that opened it

    @property
    def complete(self) -> bool:
        return len(self.data) == FRAME_BYTES


class Stream:
    """Keeps bulk IN transfers queued on EP 0x82 so the camera's 4 KB FIFO never overflows.

    Each 5-byte short packet (the frame marker) ends a transfer, so markers are found
    by transfer length, not by searching pixel data."""

    def __init__(self, cam: "Camera", size: int = 512 * 1024, count: int = 16, ep: int = 0x82):
        self.cam, self.size, self.count, self.ep = cam, size, count, ep
        self.chunks: list[Chunk] = []
        self.lock = threading.Lock()
        self.running = False
        self.transfers = []
        self.errors = 0

    def _cb(self, tr):
        st = tr.getStatus()
        # Keep the bytes of cancelled transfers too: otherwise a trickle smaller than
        # one transfer would vanish at stop() and look like "no data".
        n = tr.getActualLength()
        if n and st in (usb1.TRANSFER_COMPLETED, usb1.TRANSFER_CANCELLED, usb1.TRANSFER_TIMED_OUT):
            with self.lock:
                self.chunks.append(Chunk(time.monotonic(), bytes(tr.getBuffer()[:n]), st))
        if st not in (usb1.TRANSFER_COMPLETED, usb1.TRANSFER_CANCELLED, usb1.TRANSFER_TIMED_OUT):
            self.errors += 1
        if self.running and st != usb1.TRANSFER_CANCELLED:
            try:
                tr.submit()
            except usb1.USBError:
                self.errors += 1

    def start(self):
        self.running = True
        for _ in range(self.count):
            tr = self.cam.h.getTransfer()
            tr.setBulk(self.ep, self.size, callback=self._cb, timeout=0)
            tr.submit()
            self.transfers.append(tr)

    def stop(self):
        self.running = False
        for tr in self.transfers:
            try:
                tr.cancel()
            except usb1.USBError:
                pass
        t0 = time.monotonic()
        while any(tr.isSubmitted() for tr in self.transfers) and time.monotonic() - t0 < 2:
            time.sleep(0.01)
        self.transfers = []

    def mark(self) -> int:
        with self.lock:
            return len(self.chunks)

    def take(self, since: int = 0) -> list[Chunk]:
        with self.lock:
            return list(self.chunks[since:])

    def clear(self):
        with self.lock:
            self.chunks.clear()


def split_frames(chunks: list[Chunk]) -> tuple[list[Frame], dict]:
    """Splits the stream at marker packets. Returns frames between markers and stats.

    The bytes before the first marker are reported as `leading_bytes`."""
    frames: list[Frame] = []
    buf = bytearray()
    start_t = None
    marker = None
    odd_short = []
    leading = None
    for c in chunks:
        d = c.data
        if len(d) % 512 == 5 and d[-5:-1] == MARKER:
            buf += d[:-5]
            if start_t is None:
                leading = len(buf)
            else:
                frames.append(Frame(start_t, c.t, bytes(buf), marker))
            buf = bytearray()
            start_t, marker = c.t, d[-5:]
        else:
            if len(d) % 512:
                odd_short.append(len(d))
            buf += d
    return frames, {"leading_bytes": leading, "trailing_bytes": len(buf), "odd_short_packets": odd_short}


# --- the camera ---------------------------------------------------------------------

class Camera:
    """A PoleMaster running OpenPole or QHY's firmware."""

    def __init__(self, ids=(OPENPOLE, QHY)):
        self.h = None
        for vp in ids:
            self.h = context().openByVendorIDAndProductID(*vp)
            if self.h:
                self.id = vp
                break
        if self.h is None:
            raise RuntimeError(f"no camera with IDs {ids}")
        self.dev = self.h.getDevice()
        try:
            self.h.claimInterface(0)
        except usb1.USBError:
            pass
        self.stream: Stream | None = None
        self._pump = None
        self._pumping = False

    def close(self):
        self.stop_stream()
        try:
            self.h.releaseInterface(0)
        except usb1.USBError:
            pass
        self.h.close()

    # libusb events are handled on one background thread while streaming
    def _events(self):
        while self._pumping:
            context().handleEventsTimeout(0.05)

    def start_stream(self, **k) -> Stream:
        self.stream = Stream(self, **k)
        self.stream.start()
        self._pumping = True
        self._pump = threading.Thread(target=self._events, daemon=True)
        self._pump.start()
        return self.stream

    def stop_stream(self):
        if self.stream:
            self.stream.stop()
            self._pumping = False
            self._pump.join()
            self.stream = None

    # --- requests -------------------------------------------------------------
    def vout(self, req: int, value: int = 0, index: int = 0, data: bytes = b"", timeout: int = 2000):
        assert req not in FORBIDDEN_REQUESTS, f"request {req:02X} writes the EEPROM and is never sent"
        return self.h.controlWrite(0x40, req, value, index, bytes(data), timeout=timeout)

    def vin(self, req: int, value: int = 0, index: int = 0, length: int = 64, timeout: int = 2000) -> bytes:
        return bytes(self.h.controlRead(0xC0, req, value, index, length, timeout=timeout))

    def d1(self, *payload: int, timeout: int = 5000):
        data = bytes(payload) + bytes(16 - len(payload))
        return self.vout(0xD1, 0, 0, data, timeout=timeout)

    def d2(self) -> dict:
        r = self.vin(0xD2, length=64)
        u32 = lambda i: int.from_bytes(r[i:i + 4], "big")
        return {"clock_mhz": r[0], "remaining_us": u32(1), "exposure_us": u32(5),
                "date": tuple(r[9:12]), "a5": r[16], "buffered": int.from_bytes(r[19:22], "big"),
                "width": int.from_bytes(r[28:30], "big"), "height": int.from_bytes(r[30:32], "big"),
                "bpp": r[32], "usb_speed": r[33], "sensor_ready": r[34], "eeprom_10": r[46:48].hex(), "guid": r[48:64].hex(),
                "raw": r.hex()}

    def d3(self) -> dict:
        r = self.vin(0xD3, length=64)
        return {"cit": int.from_bytes(r[2:4], "big"), "line_us": int.from_bytes(r[10:12], "big"),
                "clock_mhz": r[12], "long_mode": r[13], "ss_counter": int.from_bytes(r[14:18], "big"),
                "effective_us": int.from_bytes(r[18:22], "big"), "raw": r.hex()}

    def reg(self, addr: int) -> int:
        """Read a sensor register (B7, read-only)."""
        return int.from_bytes(self.vin(0xB7, 0, addr, 2), "big")

    def eeprom(self, offset: int, n: int) -> bytes:
        """Read the EEPROM (CA, read-only)."""
        return self.vin(0xCA, 0, offset, n)

    # D1 commands, as the app sends them
    def init(self, mode: int = 0):
        return self.d1(0xA0, mode, 0, 1, 0, 1)

    def exposure(self, us: int):
        return self.d1(0xA3, *be(us, 4))

    def gain(self, analog: int, digital: int):
        return self.d1(0xA4, *be(analog, 2), *be(digital, 2), *be(analog, 2), *be(digital, 2),
                       *be(analog, 2), *be(digital, 2))

    def a6(self, sub: int):
        return self.d1(0xA6, sub)

    def return_to_stock(self):
        """Disabled. The FX2 core handles 0xA0 itself whatever RENUM is (TRM 3.8), so
        writing 1 to CPUCS halts the running firmware instead of handing USB back.
        See hw/INCIDENT-2026-12-08.md."""
        raise RuntimeError("return to stock through 0xA0 halts the CPU on real hardware; unplug instead")


# --- recording ---------------------------------------------------------------------

class SessionWriter:
    """Writes PoleFaster's session format (PFSESS1), so recordings replay in the app's tests.

    Format: "PFSESS1\\n", then records of byte type (1 frame, 2 log), int64 Unix ms,
    int32 payload length, payload. Frame payload: int16 width, int16 height,
    int32 exposure µs, int32 gain, int64 sequence, then the pixels, deflated."""

    def __init__(self, path: str | Path):
        self.f = open(path, "wb")
        self.f.write(b"PFSESS1\n")
        self.seq = 0

    def frame(self, pixels: bytes, exposure_us: int, gain: int, unix_ms: int | None = None, w=1280, h=960):
        body = zlib.compress(pixels, 1)
        unix_ms = unix_ms or int(time.time() * 1000)
        self.f.write(struct.pack(">BqiHHiiq", 1, unix_ms, 20 + len(body), w, h, exposure_us, gain, self.seq))
        self.f.write(body)
        self.seq += 1

    def log(self, text: str, unix_ms: int | None = None):
        b = text.encode()
        self.f.write(struct.pack(">Bqi", 2, unix_ms or int(time.time() * 1000), len(b)))
        self.f.write(b)

    def close(self):
        self.f.close()
