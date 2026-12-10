"""fx2bench: a PoleMaster test bench built on the fx2core emulator.

The bench plays every role around the FX2LP chip:

* the USB host (bus reset, enumeration, control transfers, EP1 and the EP2
  pixel stream),
* the I2C devices (an AR0130-style image sensor at 7-bit address 0x10 and a
  256-byte boot EEPROM at 0x50),
* the sensor's timing outputs (FRAME_VALID on PA0, pixel bytes into the
  slave FIFO, a sensor clock that stops when CLKOUT is turned off).

It is written from the FX2LP Technical Reference Manual and the AR0130 data
sheet only. Times are reported in microseconds of emulated wall time.
"""
from __future__ import annotations

import ctypes
import os
import random
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

HERE = Path(__file__).resolve().parent
WALL_HZ = 48_000_000
TICKS_PER_US = 48

# ----------------------------------------------------------------------------
# native core
# ----------------------------------------------------------------------------

EV_PORT, EV_CPUCS, EV_XREG, EV_EP2PKT, EV_PIXPKT, EV_PIXDROP, EV_FRAME_START, \
    EV_FV_FALL, EV_UART, EV_INPKTEND, EV_FIFORESET, EV_IFCONFIG, EV_SENSOR_IDLE, \
    EV_IRQ, EV_HALT = range(1, 16)

A_EP0BCL, A_EP0CS, A_SUDPTR, A_EP1INBC, A_EP1OUTBC, A_USBCS, A_HALT, A_EP2 = \
    0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80
A_HSNAK = 0x100
A_EP2OUT = 0x200
A_EP6IN = 0x400


class Event(ctypes.Structure):
    _fields_ = [("wall", ctypes.c_uint64), ("q", ctypes.c_uint64),
                ("type", ctypes.c_uint32), ("a", ctypes.c_uint32),
                ("b", ctypes.c_uint32), ("c", ctypes.c_uint32),
                ("data", ctypes.c_uint8 * 16)]


def _build_lib() -> ctypes.CDLL:
    src = HERE / "fx2core.c"
    hdr = HERE / "fx2core.h"
    out_dir = Path(os.environ.get("FX2BENCH_BUILD", HERE / "build"))
    out_dir.mkdir(parents=True, exist_ok=True)
    lib = out_dir / "libfx2core.so"
    if not lib.exists() or lib.stat().st_mtime < max(src.stat().st_mtime, hdr.stat().st_mtime):
        cc = os.environ.get("CC", "cc")
        tmp = lib.with_suffix(f".so.{os.getpid()}.tmp")  # unique per process: pytest -n builds in parallel
        subprocess.run([cc, "-O2", "-shared", "-fPIC", str(src), "-o", str(tmp)], check=True)
        tmp.replace(lib)
    dll = ctypes.CDLL(str(lib))
    P = ctypes.c_void_p
    dll.fx2_new.restype = P
    dll.fx2_free.argtypes = [P]
    dll.fx2_reset.argtypes = [P]
    dll.fx2_run.argtypes = [P, ctypes.c_uint64, ctypes.c_uint64]
    dll.fx2_run.restype = ctypes.c_uint32
    for name in ("fx2_xmem", "fx2_iram", "fx2_sfrmem", "fx2_cov"):
        getattr(dll, name).argtypes = [P]
        getattr(dll, name).restype = ctypes.POINTER(ctypes.c_uint8)
    for name in ("fx2_wall", "fx2_cycles", "fx2_pclk", "fx2_osc_off_wall"):
        getattr(dll, name).argtypes = [P]
        getattr(dll, name).restype = ctypes.c_uint64
    dll.fx2_pc.argtypes = [P]
    dll.fx2_set_pc.argtypes = [P, ctypes.c_int]
    dll.fx2_halted.argtypes = [P]
    dll.fx2_get.argtypes = [P, ctypes.c_int]
    dll.fx2_setv.argtypes = [P, ctypes.c_int, ctypes.c_int]
    dll.fx2_irq.argtypes = [P, ctypes.c_int, ctypes.c_int]
    dll.fx2_resume_irq.argtypes = [P]
    dll.fx2_sensor.argtypes = [P] + [ctypes.c_uint32] * 5 + [ctypes.c_int, ctypes.c_int]
    dll.fx2_events.argtypes = [P, ctypes.POINTER(Event), ctypes.c_int]
    dll.fx2_events_lost.argtypes = [P]
    dll.fx2_events_lost.restype = ctypes.c_uint32
    dll.fx2_event_size.restype = ctypes.c_int
    assert dll.fx2_event_size() == ctypes.sizeof(Event)
    return dll


_LIB: Optional[ctypes.CDLL] = None


def lib() -> ctypes.CDLL:
    global _LIB
    if _LIB is None:
        _LIB = _build_lib()
    return _LIB


I2C_START = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)
I2C_WRITE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)
I2C_READ = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)
I2C_STOP = ctypes.CFUNCTYPE(None)
PIN_CB = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_int, ctypes.c_int)


def load_hex(path) -> dict[int, int]:
    mem: dict[int, int] = {}
    base = 0
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line.startswith(":"):
            continue
        b = bytes.fromhex(line[1:])
        n, addr, typ = b[0], (b[1] << 8) | b[2], b[3]
        if typ == 0:
            for i in range(n):
                mem[base + addr + i] = b[4 + i]
        elif typ == 4:
            base = ((b[4] << 8) | b[5]) << 16
        elif typ == 1:
            break
    return mem


def c2_image(eeprom: bytes) -> dict[int, int]:
    """The RAM contents a 'C2 Load' writes from a boot EEPROM (TRM 3.4.3): records of a
    10-bit length and a start address, then data, ending with the single-byte load of 0x00
    into CPUCS (80 01 E6 00 00). Raises ValueError on anything the chip would not load."""
    e = bytes(eeprom)
    if len(e) < 8 or e[0] != 0xC2:
        raise ValueError("not a C2 image")
    mem: dict[int, int] = {}
    i = 8
    while True:
        if i + 4 > len(e):
            raise ValueError("records run past the end of the EEPROM")
        last = bool(e[i] & 0x80)
        n = ((e[i] & 0x03) << 8) | e[i + 1]
        addr = (e[i + 2] << 8) | e[i + 3]
        data = e[i + 4:i + 4 + n]
        if len(data) != n:
            raise ValueError("record at EEPROM 0x%02X runs past the end" % i)
        if last:
            if (n, addr, data) != (1, 0xE600, b"\x00"):
                raise ValueError("the last record must load 0x00 into CPUCS")
            return mem
        for k, v in enumerate(data):
            a = addr + k
            if not (a < 0x4000 or 0xE000 <= a < 0xE200):
                raise ValueError("record loads 0x%04X, outside the RAM a C2 load can reach" % a)
            mem[a] = v
        i += 4 + n


# ----------------------------------------------------------------------------
# I2C devices
# ----------------------------------------------------------------------------

@dataclass
class I2CTransaction:
    addr: int                 # 7-bit address
    read: bool
    data: list[int]
    acked: bool
    t_us: float               # start time
    khz: int                  # bus speed
    restart: bool = False     # began with a repeated start

    def __repr__(self) -> str:
        d = " ".join("%02X" % v for v in self.data)
        return f"<I2C {'R' if self.read else 'W'} 0x{self.addr:02X} [{d}] @{self.t_us:.0f}us>"


class Sensor:
    """AR0130-style sensor: 16-bit registers, 16-bit big-endian values."""

    ADDR = 0x10
    DEFAULTS = {
        0x3000: 0x2402,   # chip_version_reg
        0x3002: 0x0002,   # y_addr_start
        0x3004: 0x0000,   # x_addr_start
        0x3006: 0x03C5,   # y_addr_end
        0x3008: 0x04FF,   # x_addr_end
        0x300A: 0x03DE,   # frame_length_lines
        0x300C: 0x0672,   # line_length_pck
        0x3012: 0x0010,   # coarse_integration_time
        0x301A: 0x10D8,   # reset_register
        0x30B0: 0x1300,   # digital_test
        0x3EE4: 0xD208,
    }

    def __init__(self, bench: "Bench", overrides: Optional[dict[int, int]] = None):
        self.bench = bench
        self.overrides = dict(overrides or {})
        self.regs: dict[int, int] = {}
        self.ptr = 0
        self.wbuf: list[int] = []
        self.writes: list[tuple[float, int, int]] = []    # (t_us, reg, value)
        self.sequencer: list[int] = []
        self.in_reset = False
        self.hard_resets = 0
        self.reset_registers()

    def reset_registers(self):
        self.regs = dict(self.DEFAULTS)
        self.regs.update(self.overrides)
        self.sequencer = []
        self.push_timing()

    def get(self, reg: int) -> int:
        return self.regs.get(reg, 0)

    def push_timing(self):
        r = self.regs
        rows = max(0, r.get(0x3006, 0) - r.get(0x3002, 0) + 1)
        cols = max(0, r.get(0x3008, 0) - r.get(0x3004, 0) + 1)
        streaming = 1 if r.get(0x301A, 0) & 0x0004 else 0
        lib().fx2_sensor(self.bench.m, r.get(0x300A, 0), r.get(0x300C, 1), r.get(0x3012, 0),
                         rows, cols, streaming, 1 if self.in_reset else 0)

    # I2C protocol
    def start(self, read: bool) -> bool:
        self.wbuf = []
        return True

    def write(self, byte: int) -> bool:
        self.wbuf.append(byte)
        if len(self.wbuf) == 2:
            self.ptr = (self.wbuf[0] << 8) | self.wbuf[1]
        elif len(self.wbuf) >= 4 and len(self.wbuf) % 2 == 0:
            value = (self.wbuf[-2] << 8) | self.wbuf[-1]
            reg = self.ptr
            self._write_reg(reg, value)
            if reg != 0x3086:
                self.ptr = (self.ptr + 2) & 0xFFFF
        return True

    def read(self) -> int:
        word = self.get(self.ptr & 0xFFFE)
        b = (word >> 8) if not (self.ptr & 1) else (word & 0xFF)
        self.ptr = (self.ptr + 1) & 0xFFFF
        return b

    def stop(self):
        self.wbuf = []

    def _write_reg(self, reg: int, value: int):
        self.writes.append((self.bench.now_us(), reg, value))
        if reg == 0x3086:
            self.sequencer.append(value)
            return
        if reg == 0x301A and value & 0x0001:
            # soft reset: registers return to defaults, the reset bit self-clears
            self.reset_registers()
            return
        self.regs[reg] = value
        if reg in (0x3002, 0x3004, 0x3006, 0x3008, 0x300A, 0x300C, 0x3012, 0x301A):
            self.push_timing()

    def set_reset_pin(self, level_high: bool):
        was = self.in_reset
        self.in_reset = not level_high
        if was and not self.in_reset:
            self.hard_resets += 1
            self.reset_registers()
        self.push_timing()


class Eeprom:
    """256-byte boot EEPROM with one address byte (FX2 'C0'/'C2' load style)."""

    ADDR = 0x50

    def __init__(self, contents: bytes):
        self.mem = bytearray(contents.ljust(256, b"\xff")[:256])
        self.ptr = 0
        self.first = True
        self.writes: list[tuple[int, bytes]] = []

    def start(self, read: bool) -> bool:
        self.first = not read
        self._wdata = bytearray()
        return True

    def write(self, byte: int) -> bool:
        if self.first:
            self.ptr = byte
            self.first = False
            self._wstart = byte
        else:
            self.mem[self.ptr] = byte
            self._wdata.append(byte)
            self.ptr = (self.ptr + 1) & 0xFF
        return True

    def read(self) -> int:
        v = self.mem[self.ptr]
        self.ptr = (self.ptr + 1) & 0xFF
        return v

    def stop(self):
        if getattr(self, "_wdata", None):
            self.writes.append((self._wstart, bytes(self._wdata)))
        self._wdata = bytearray()


def default_eeprom(vid=0x1618, pid=0x0940, model=0x06, submodel=0x00, guid=None) -> bytes:
    e = bytearray(b"\xff" * 256)
    e[0:8] = bytes([0xC0, vid & 0xFF, vid >> 8, pid & 0xFF, pid >> 8, 0x00, 0x00, 0x00])
    e[0x10] = model
    e[0x11] = submodel
    g = guid if guid is not None else bytes(range(0xA0, 0xB0))
    e[0x18:0x28] = g
    return bytes(e)


# ----------------------------------------------------------------------------
# results
# ----------------------------------------------------------------------------

@dataclass
class Control:
    status: str                    # "ok", "stall", "timeout"
    data: bytes = b""
    t_us: float = 0.0              # completion time
    duration_us: float = 0.0
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass
class StreamEntry:
    t_us: float
    kind: str                      # "cpu" (committed by firmware) or "pix" (from the FIFO)
    length: int                    # total bytes
    head: bytes = b""              # first bytes of a CPU packet
    packets: int = 1


@dataclass
class Frame:
    marker_t_us: float
    marker: bytes                  # first bytes of the marker packet
    marker_len: int
    nbytes: int                    # bytes after the marker, up to the next marker
    complete: bool                 # nbytes == expected
    sensor_frame: Optional[int] = None
    exposure_us: Optional[float] = None


EP1_TURNAROUND_US = 125


class BenchError(AssertionError):
    pass


# ----------------------------------------------------------------------------
# the bench
# ----------------------------------------------------------------------------

class Bench:
    def __init__(self, hexfile, *, eeprom: Optional[bytes] = None,
                 sensor_regs: Optional[dict[int, int]] = None, speed: str = "high"):
        L = lib()
        self.L = L
        self.m = ctypes.c_void_p(L.fx2_new())
        L.fx2_reset(self.m)
        self.x = L.fx2_xmem(self.m)
        self.iram = L.fx2_iram(self.m)
        self.sfr = L.fx2_sfrmem(self.m)
        self.image = dict(hexfile) if isinstance(hexfile, dict) else load_hex(hexfile)
        for a, v in self.image.items():
            if a < 0x10000:
                self.x[a] = v
        self.speed = speed
        self.sensor = Sensor(self, sensor_regs)
        self.eeprom = Eeprom(eeprom if eeprom is not None else default_eeprom())
        self.devices = {Sensor.ADDR: self.sensor, Eeprom.ADDR: self.eeprom}
        self.i2c_log: list[I2CTransaction] = []
        self._i2c_cur: Optional[I2CTransaction] = None
        self._i2c_dev = None
        self.port_log: list[tuple[float, int, int, int]] = []     # (t, port, out, oe)
        self.cpucs_log: list[tuple[float, int, int]] = [(0.0, 0x02, 0)]   # (t, value, pclk)
        self.xreg_log: list[tuple[float, int, int]] = []
        self.ifconfig_log: list[tuple[float, int]] = []
        self.fiforeset_log: list[tuple[float, int]] = []
        self.inpktend_log: list[tuple[float, int]] = []
        self.stream: list[StreamEntry] = []
        self.sensor_frames: list[tuple[float, int, int, int, int]] = []   # (t, frame, cit, llp, pclk)
        self.fv_falls: list[tuple[float, int, int]] = []
        self.pix_dropped = 0
        self.uart = bytearray()
        self.ep1_in_queue: list[bytes] = []
        self.ep2_out_queue: list[bytes] = []   # host packets in CPU-owned EP2 buffers behind the current one
        self.ep6_in: list[bytes] = []          # packets the firmware committed to EP6 IN, in order
        self.ep1in_snapshot: Optional[bytes] = None
        self.usb_connected = True         # enumerated as the bare FX2 loader
        self.renum = False
        self.configured = False
        self.address = 0
        self.descriptors: dict = {}
        self.reconnect_pending = False
        self.disconnect_count = 0
        self._ctrl = None
        self.last_events_lost = 0
        self._pa1 = True
        self._keep = [
            I2C_START(self._cb_start), I2C_WRITE(self._cb_write),
            I2C_READ(self._cb_read), I2C_STOP(self._cb_stop), PIN_CB(self._cb_pin)]
        L.fx2_callbacks.argtypes = [ctypes.c_void_p] + [type(k) for k in self._keep]
        L.fx2_callbacks(self.m, *self._keep)
        L.fx2_setv(self.m, 3, 1)    # connected (as the loader device)
        L.fx2_setv(self.m, 4, 1 if speed == "high" else 0)

    def close(self):
        if self.m:
            self.L.fx2_free(self.m)
            self.m = None

    @classmethod
    def c2_boot(cls, eeprom: bytes, *, sensor_regs: Optional[dict[int, int]] = None,
                speed: str = "high", seed: int = 1) -> "Bench":
        """Power on with a 'C2 Load' boot EEPROM (TRM 3.4.3): the core copies the records into
        RAM, sets RENUM=1 and starts the CPU at 0x0000; it connects unless the configuration
        byte has DISCON set. RAM the load does not write, the EP2 buffers and their byte
        counts, and the 8051's internal RAM are undefined after power-on: the bench fills
        them with random bytes. EP2 is OUT after reset (EP2CFG 0xA2) with both buffers
        belonging to the CPU (EP2CS 0x28), so the EP2 OUT model starts in that state.
        Nothing runs until the host does something (bus_reset, enumerate, run_*)."""
        mem = c2_image(eeprom)
        b = cls(mem, eeprom=eeprom, sensor_regs=sensor_regs, speed=speed)
        rnd = random.Random(seed)
        for a in list(range(0x4000)) + list(range(0xE000, 0xE200)):
            if a not in mem:
                b.x[a] = rnd.randrange(256)
        for a in range(0xF000, 0xF400):
            b.x[a] = rnd.randrange(256)
        b.x[0xE690] = rnd.randrange(8)
        b.x[0xE691] = rnd.randrange(256)
        b.x[0xE740] = rnd.randrange(256)
        b.x[0xE741] = rnd.randrange(256)
        b.x[0xE68A] = rnd.randrange(256)          # EP0BCH: undefined at power-on (TRM 8.6.1.2)
        for a in range(8, 0x100):
            b.iram[a] = rnd.randrange(256)
        for a in range(8):
            b.iram[a] = rnd.randrange(256)        # bank 0 registers too
        b.x[0xE680] |= 0x02                       # RENUM
        b.renum = True
        b.L.fx2_setv(b.m, 20, 1)
        if eeprom[7] & 0x40:
            b.usb_connected = False
            b.L.fx2_setv(b.m, 3, 0)
        return b

    # --- time -------------------------------------------------------------
    def now_us(self) -> float:
        return self.L.fx2_wall(self.m) / TICKS_PER_US

    @property
    def cpu_mhz(self) -> int:
        return self.L.fx2_get(self.m, 11)

    # --- I2C callbacks ----------------------------------------------------
    def _i2c_khz(self) -> int:
        return 400 if self.x[0xE67A] & 1 else 100

    def _cb_start(self, addr8: int) -> int:
        restart = self._i2c_cur is not None
        if self._i2c_cur is not None:
            self._finish_i2c()
        addr = addr8 >> 1
        read = bool(addr8 & 1)
        dev = self.devices.get(addr)
        ack = bool(dev and dev.start(read))
        self._i2c_dev = dev if ack else None
        self._i2c_cur = I2CTransaction(addr, read, [], ack, self.now_us(), self._i2c_khz(), restart)
        return 1 if ack else 0

    def _cb_write(self, byte: int) -> int:
        if self._i2c_cur is None:
            return 0
        self._i2c_cur.data.append(byte)
        if self._i2c_dev is None:
            return 0
        return 1 if self._i2c_dev.write(byte) else 0

    def _cb_read(self, ack: int) -> int:
        v = self._i2c_dev.read() if self._i2c_dev is not None else 0xFF
        if self._i2c_cur is not None:
            self._i2c_cur.data.append(v)
        return v

    def _cb_stop(self):
        self._finish_i2c()

    def _finish_i2c(self):
        if self._i2c_cur is not None:
            self.i2c_log.append(self._i2c_cur)
            if self._i2c_dev is not None:
                self._i2c_dev.stop()
        self._i2c_cur = None
        self._i2c_dev = None

    def _cb_pin(self, port: int, out: int, oe: int):
        if port == 0:
            level = bool(out & 2) if (oe & 2) else True
            if level != self._pa1:
                self._pa1 = level
                self.sensor.set_reset_pin(level)

    # --- events -----------------------------------------------------------
    def drain(self):
        buf = (Event * 4096)()
        while True:
            n = self.L.fx2_events(self.m, buf, 4096)
            for i in range(n):
                self._event(buf[i])
            if n < 4096:
                break
        lost = self.L.fx2_events_lost(self.m)
        if lost != self.last_events_lost:
            self.last_events_lost = lost
            raise BenchError("event log overflow: the bench lost %d events" % lost)

    def _event(self, e: Event):
        t = e.wall / TICKS_PER_US
        k = e.type
        if k == EV_PORT:
            self.port_log.append((t, e.a, e.b, e.c))
        elif k == EV_CPUCS:
            self.cpucs_log.append((t, e.a, e.q))
        elif k == EV_XREG:
            self.xreg_log.append((t, e.a, e.b))
        elif k == EV_EP2PKT:
            self.stream.append(StreamEntry(t, "cpu", e.a, bytes(e.data[:min(16, e.a)])))
        elif k == EV_PIXPKT:
            n = e.a * e.b
            if self.stream and self.stream[-1].kind == "pix" and e.b == 512 and self.stream[-1].length % 512 == 0:
                self.stream[-1].length += n
                self.stream[-1].packets += e.a
            else:
                self.stream.append(StreamEntry(t, "pix", n, packets=e.a))
        elif k == EV_PIXDROP:
            self.pix_dropped += e.b
        elif k == EV_FRAME_START:
            self.sensor_frames.append((t, e.a, e.b, e.c, e.q))
        elif k == EV_FV_FALL:
            self.fv_falls.append((t, e.a, e.q))
        elif k == EV_UART:
            self.uart.append(e.b)
        elif k == EV_INPKTEND:
            self.inpktend_log.append((t, e.a))
        elif k == EV_FIFORESET:
            self.fiforeset_log.append((t, e.a))
            if e.a & 0x0F == 2:
                self.ep2_out_queue.clear()        # packets in EP2 OUT buffers are dropped
        elif k == EV_IFCONFIG:
            self.ifconfig_log.append((t, e.a))

    # --- running ----------------------------------------------------------
    def _step(self, until_wall: int) -> int:
        """Run the CPU until until_wall or until something needs attention."""
        reason = self.L.fx2_run(self.m, 1 << 62, until_wall)
        self.drain()
        if self.L.fx2_halted(self.m):
            raise BenchError("CPU halted on an invalid opcode at 0x%04X" % self.L.fx2_get(self.m, 12))
        if reason:
            self._attention(reason)
        return reason

    def run_us(self, us: float):
        target = self.L.fx2_wall(self.m) + int(us * TICKS_PER_US)
        while self.L.fx2_wall(self.m) < target:
            chunk = min(target, self.L.fx2_wall(self.m) + 20 * 48_000)   # drain every 20 ms
            self._step(chunk)
            self._service_reconnect()

    def run_ms(self, ms: float):
        self.run_us(ms * 1000)

    def run_until(self, pred: Callable[[], bool], timeout_ms: float, poll_us: float = 100) -> bool:
        end = self.L.fx2_wall(self.m) + int(timeout_ms * 1000 * TICKS_PER_US)
        while True:
            if pred():
                return True
            if self.L.fx2_wall(self.m) >= end:
                return False
            self._step(min(end, self.L.fx2_wall(self.m) + int(poll_us * TICKS_PER_US)))
            self._service_reconnect()

    # --- USB device side --------------------------------------------------
    def _attention(self, reason: int):
        if reason & A_USBCS:
            usbcs = self.x[0xE680]
            self.renum = bool(usbcs & 0x02)
            discon = bool(usbcs & 0x08)
            if discon and self.usb_connected:
                self.usb_connected = False
                self.configured = False
                self.disconnect_count += 1
                self.L.fx2_setv(self.m, 3, 0)
            elif not discon and not self.usb_connected:
                self.reconnect_pending = True
                self._reconnect_at = self.L.fx2_wall(self.m) + 2 * 48_000
        if reason & A_EP2OUT:
            self._ep2_out_released()
        if reason & A_EP6IN:
            n = ((self.x[0xE698] & 7) << 8) | self.x[0xE699]
            self.ep6_in.append(bytes(self.x[0xF800:0xF800 + n]))
        if reason & A_EP1INBC:
            n = self.x[0xE68F]
            self.ep1in_snapshot = bytes(self.x[0xE7C0 + i] for i in range(min(n, 64)))
            self._ep1in_armed_at = self.L.fx2_wall(self.m)
        if self._ctrl is not None:
            self._ctrl.on_attention(reason)

    def _service_reconnect(self):
        if self.reconnect_pending and self.L.fx2_wall(self.m) >= self._reconnect_at:
            self.reconnect_pending = False
            self.usb_connected = True
            self.L.fx2_setv(self.m, 3, 1)
            self.bus_reset()
            if self.renum and self.auto_enumerate:
                self.enumerate()

    auto_enumerate = True
    setup_gap_us = 250

    def bus_reset(self):
        """USB bus reset, then the high-speed handshake if the host is high speed."""
        self.configured = False
        self.address = 0
        self.L.fx2_setv(self.m, 4, 0)
        self.x[0xE687] = 0
        self.L.fx2_irq(self.m, 0xE65D, 0x10)       # URES
        self.run_us(1000)
        if self.speed == "high":
            self.L.fx2_setv(self.m, 4, 1)
            self.L.fx2_irq(self.m, 0xE65D, 0x20)   # HSGRANT
            self.run_us(1000)

    @property
    def oscillator_stopped(self) -> bool:
        """The FX2's oscillator is stopped (USB suspend, TRM 6.2): no CPU, timers or CLKOUT."""
        return bool(self.L.fx2_get(self.m, 14))

    def suspend(self, within_us: float = 7000, step_us: float = 50):
        """The bus goes idle. The FX2 raises SUSP after 3 ms of it (TRM 6.2), and USB 2.0 7.2.3
        wants suspend current within 10 ms of it, so the firmware has 7 ms from the interrupt.
        Runs until the oscillator stops or within_us has passed. suspend_irq_us is when SUSP
        was raised; suspend_stopped_us is when the oscillator stopped, or None."""
        self.L.fx2_setv(self.m, 10, 1)
        self.L.fx2_irq(self.m, 0xE65D, 0x08)       # SUSP
        self.suspend_irq_us = self.now_us()
        self.suspend_stopped_us = None
        end = self.suspend_irq_us + within_us
        while self.now_us() < end:
            self.run_us(step_us)
            if self.oscillator_stopped:
                self.suspend_stopped_us = self.L.fx2_osc_off_wall(self.m) / TICKS_PER_US
                break

    def resume(self):
        self.L.fx2_setv(self.m, 10, 0)
        self.L.fx2_resume_irq(self.m)
        self.run_us(5000)

    # --- control transfers --------------------------------------------------
    def control(self, bmRequestType: int, bRequest: int, wValue: int = 0, wIndex: int = 0,
                data: bytes | int = 0, timeout_ms: float = 1000) -> Control:
        """Run one control transfer. data is the OUT payload (bytes) or the IN length (int)."""
        if not self.usb_connected:
            return Control("timeout", note="device not connected")
        if isinstance(data, int):
            wLength, payload = data, b""
        else:
            wLength, payload = len(data), bytes(data)
        t0 = self.now_us()
        if bmRequestType == 0x00 and bRequest == 0x05:
            # SET_ADDRESS is handled by the FX2 itself
            self.address = wValue & 0x7F
            self.x[0xE687] = self.address
            return Control("ok", t_us=t0)
        if bRequest == 0xA0 and bmRequestType in (0x40, 0xC0):
            # "Firmware Load" is answered by the USB core itself, whatever RENUM is
            # (TRM 3.8: "always handled by the FX2, regardless of the state of the RENUM bit").
            return self._firmware_load(bmRequestType & 0x80 != 0, wValue, wLength, payload, t0)
        if not self.renum:
            return self._loader_control(bmRequestType, bRequest, wValue, wIndex, wLength, payload, t0)
        # A real host never sends a SETUP right after the previous status stage;
        # leave at least a couple of microframes between transfers.
        self.run_us(self.setup_gap_us)
        t0 = self.now_us()
        setup = struct.pack("<BBHHH", bmRequestType, bRequest, wValue, wIndex, wLength)
        for i, b in enumerate(setup):
            self.x[0xE6B8 + i] = b
        self.x[0xE6A0] = (self.x[0xE6A0] & ~0x01 & 0xFF) | 0x80     # HSNAK set, STALL cleared
        self.L.fx2_setv(self.m, 0, 0)
        ctl = _ControlState(self, bmRequestType & 0x80 != 0, wLength, payload)
        self._ctrl = ctl
        try:
            self.L.fx2_irq(self.m, 0xE65D, 0x04)    # SUTOK
            self.L.fx2_irq(self.m, 0xE65D, 0x01)    # SUDAV
            ok = self.run_until(lambda: ctl.finished, timeout_ms, poll_us=50)
        finally:
            self._ctrl = None
        t1 = self.now_us()
        if not ok:
            return Control("timeout", bytes(ctl.data), t1, t1 - t0)
        return Control(ctl.result, bytes(ctl.data), t1, t1 - t0, ctl.note)

    @property
    def cpu_in_reset(self) -> bool:
        return bool(self.L.fx2_get(self.m, 13))

    def _firmware_load(self, read: bool, addr: int, wLength: int, payload: bytes, t0) -> Control:
        """0xA0 as the core handles it: internal RAM (0x0000-0x3FFF, 0xE000-0xE1FF) and,
        for writes, CPUCS.0 only (TRM 3.8: CPUCS is the only register it can write;
        TRM 7.4: a CPU reset keeps the I/O ports, endpoints, address and RENUM)."""
        def ok_addr(a):
            return a < 0x4000 or 0xE000 <= a < 0xE200
        if read:
            data = bytes(self.x[(addr + i) & 0xFFFF] if ok_addr(addr + i) else 0
                         for i in range(wLength))
            return Control("ok", data, t0, note="firmware load (core)")
        for i, b in enumerate(payload):
            a = addr + i
            if a == 0xE600:
                self.L.fx2_setv(self.m, 14, b & 1)
            elif ok_addr(a):
                self.x[a] = b
        return Control("ok", b"", t0, note="firmware load (core)")

    def _loader_control(self, bmRT, bReq, wValue, wIndex, wLength, payload, t0) -> Control:
        """Requests answered by the FX2's built-in USB core while RENUM=0."""
        if bmRT == 0x80 and bReq == 6 and (wValue >> 8) == 1:
            vid, pid, did = 0x04B4, 0x8613, 0xA001
            e = self.eeprom.mem
            if e[0] in (0xC0, 0xC2):
                vid, pid, did = e[1] | e[2] << 8, e[3] | e[4] << 8, e[5] | e[6] << 8
            d = struct.pack("<BBHBBBBHHHBBBB", 18, 1, 0x0200, 0xFF, 0xFF, 0xFF, 64,
                            vid, pid, did, 0, 0, 0, 1)
            return Control("ok", d[:wLength], t0)
        if bmRT == 0x00 and bReq == 9:
            return Control("ok", b"", t0)
        return Control("stall", b"", t0)

    # standard requests
    def get_descriptor(self, dtype: int, index: int = 0, length: int = 255, lang: int = 0) -> Control:
        return self.control(0x80, 6, (dtype << 8) | index, lang, length)

    def enumerate(self) -> dict:
        """Enumerate the way a typical host does, keeping the descriptors."""
        d = {}
        r = self.get_descriptor(1, 0, 64)
        if not r.ok:
            raise BenchError("GET_DESCRIPTOR(device) failed: %s" % r.status)
        self.control(0x00, 5, 7)
        r = self.get_descriptor(1, 0, 18)
        d["device"] = r.data
        r = self.get_descriptor(2, 0, 9)
        if r.ok and len(r.data) >= 4:
            total = r.data[2] | r.data[3] << 8
            r = self.get_descriptor(2, 0, total)
            d["config"] = r.data
        if self.speed == "high":
            d["qualifier"] = self.get_descriptor(6, 0, 10).data
        r = self.get_descriptor(3, 0, 255)
        d["lang"] = r.data
        dev = d.get("device", b"")
        for name, off in (("manufacturer", 14), ("product", 15), ("serial", 16)):
            if len(dev) > off and dev[off]:
                s = self.get_descriptor(3, dev[off], 255, 0x0409)
                d[name] = s.data
        r = self.control(0x00, 9, 1)
        if r.ok:
            self.configured = True
        self.descriptors = d
        return d

    def power_on(self, timeout_ms: float = 3000) -> dict:
        """Release the CPU from reset, wait for re-enumeration, then enumerate."""
        self.auto_enumerate = False
        ok = self.run_until(lambda: self.disconnect_count > 0 and self.usb_connected and self.renum,
                            timeout_ms)
        self.auto_enumerate = True
        if not ok:
            raise BenchError("firmware did not re-enumerate (DISCON/RENUM) within %d ms" % timeout_ms)
        self.run_us(1000)
        return self.enumerate()

    # --- EP1 ---------------------------------------------------------------
    def ep1_out(self, data: bytes, timeout_ms: float = 100) -> bool:
        if not (self.x[0xE610] & 0x80):
            return False
        ok = self.run_until(lambda: self.L.fx2_get(self.m, 2) == 1, timeout_ms)
        if not ok:
            return False
        for i, b in enumerate(data[:64]):
            self.x[0xE780 + i] = b
        self.x[0xE68D] = len(data[:64])
        self.L.fx2_setv(self.m, 2, 0)
        self.L.fx2_irq(self.m, 0xE65F, 0x08)
        return True

    def ep1_in(self, timeout_ms: float = 50) -> Optional[bytes]:
        if not (self.x[0xE611] & 0x80):
            return None
        ok = self.run_until(lambda: self.L.fx2_get(self.m, 1) == 1, timeout_ms)
        if not ok:
            return None
        # A host takes at least one microframe (125 us) to pick up newly armed data.
        ready = getattr(self, "_ep1in_armed_at", 0) + int(EP1_TURNAROUND_US * TICKS_PER_US)
        if self.L.fx2_wall(self.m) < ready:
            self._step(ready)
        data = self.ep1in_snapshot or b""
        self.ep1in_snapshot = None
        self.L.fx2_setv(self.m, 1, 0)
        self.L.fx2_irq(self.m, 0xE65F, 0x04)
        return data

    # --- EP2 OUT (with the EP2 OUT model on: Bench.c2_boot) ----------------------
    @property
    def ep2_out_bad_releases(self) -> int:
        """EP2BCL writes the firmware made with no EP2 buffer to hand back."""
        return self.L.fx2_get(self.m, 23)

    def ep2_out(self, data: bytes, timeout_ms: float = 100) -> bool:
        """Send one bulk OUT packet to EP2, waiting (NAK) until a buffer is armed. The
        packet becomes visible at EP2FIFOBUF (0xF000) when it is the oldest one the CPU
        holds. Returns False if no buffer was armed within timeout_ms."""
        data = bytes(data)
        if not self.L.fx2_get(self.m, 20):
            raise BenchError("EP2 OUT is not modelled on this bench (use Bench.c2_boot)")
        if not 0 <= len(data) <= 512:
            raise BenchError("EP2 OUT packets are 0-512 bytes")
        ok = self.run_until(lambda: self.L.fx2_get(self.m, 22) > 0, timeout_ms, poll_us=20)
        if not ok:
            return False
        self.run_us(1 + len(data) / 50)           # the packet's time on a high-speed bus
        cpu = self.L.fx2_get(self.m, 21)
        self.L.fx2_setv(self.m, 22, self.L.fx2_get(self.m, 22) - 1)
        if cpu == 0:
            self._ep2_out_present(data)
        else:
            self.ep2_out_queue.append(data)
        self.L.fx2_setv(self.m, 21, cpu + 1)
        self.L.fx2_irq(self.m, 0xE65F, 0x10)      # EPIRQ.EP2
        return True

    def _ep2_out_present(self, data: bytes):
        for i, v in enumerate(data):
            self.x[0xF000 + i] = v
        self.x[0xE690] = len(data) >> 8
        self.x[0xE691] = len(data) & 0xFF

    def _ep2_out_released(self):
        """The firmware wrote EP2BCL: its current buffer went back to the host. The next
        buffer it holds, if any, becomes the one at 0xF000."""
        if self.ep2_out_queue and self.L.fx2_get(self.m, 21) > 0:
            self._ep2_out_present(self.ep2_out_queue.pop(0))

    # --- streams -------------------------------------------------------------
    def stream_mark(self) -> int:
        return len(self.stream)

    def frames(self, since: int = 0, expected: int = 1280 * 960) -> list[Frame]:
        """Split the EP2 stream at 'AA 11 CC EE' marker packets, as the app does."""
        out: list[Frame] = []
        cur: Optional[Frame] = None
        for e in self.stream[since:]:
            if e.kind == "cpu" and e.head[:4] == b"\xAA\x11\xCC\xEE":
                if cur is not None:
                    cur.complete = cur.nbytes == expected
                    out.append(cur)
                cur = Frame(e.t_us, e.head, e.length, 0, False)
            elif cur is not None:
                cur.nbytes += e.length
        if cur is not None:
            cur.complete = cur.nbytes == expected
            out.append(cur)
        for f in out:
            self._attach_exposure(f)
        return out

    def unmarked_bytes(self, since: int = 0) -> int:
        n = 0
        for e in self.stream[since:]:
            if e.kind == "cpu" and e.head[:4] == b"\xAA\x11\xCC\xEE":
                break
            n += e.length
        return n

    # --- exposure measurement ------------------------------------------------
    def _clock_segments(self):
        """(wall_us, pclk, pclk_per_us) segments of the sensor clock."""
        segs = []
        for t, v, p in self.cpucs_log:
            mhz = (12, 24, 48, 48)[(v >> 3) & 3]
            rate = mhz if v & 2 else 0
            segs.append((t, p, rate))
        return segs

    def wall_at_pclk(self, pclk: int) -> float:
        """Earliest wall time (us) at which the sensor clock count reached pclk."""
        segs = self._clock_segments()
        for i, (t, p, rate) in enumerate(segs):
            nxt = segs[i + 1] if i + 1 < len(segs) else None
            if rate == 0:
                if p >= pclk:
                    return t
                continue
            end_p = nxt[1] if nxt else None
            if p >= pclk:
                return t
            if end_p is None or pclk < end_p:
                return t + (pclk - p) / rate
        return float("nan")

    def frame_exposure_us(self, frame_no: int) -> Optional[float]:
        for t, fno, cit, llp, pclk in self.sensor_frames:
            if fno == frame_no:
                start = self.wall_at_pclk(max(0, pclk - cit * llp))
                return t - start
        return None

    def _attach_exposure(self, f: Frame):
        for t, fno, cit, llp, pclk in self.sensor_frames:
            if t >= f.marker_t_us:
                f.sensor_frame = fno
                f.exposure_us = self.frame_exposure_us(fno)
                return

    # --- pins ----------------------------------------------------------------
    def pin(self, port: str, bit: int, at_us: Optional[float] = None) -> Optional[int]:
        """Output level of a port pin (None while it is an input)."""
        p = "ABCDE".index(port.upper())
        if at_us is None:
            oe = self.sfr[[0xB2, 0xB3, 0xB4, 0xB5, 0xB6][p] - 0x80]
            out = self.sfr[[0x80, 0x90, 0xA0, 0xB0, 0xB1][p] - 0x80]
            if not (oe >> bit) & 1:
                return None
            return (out >> bit) & 1
        level = None
        for t, pp, out, oe in self.port_log:
            if t > at_us:
                break
            if pp == p:
                level = ((out >> bit) & 1) if (oe >> bit) & 1 else None
        return level

    def pin_changes(self, port: str, bit: int, since_us: float = 0.0) -> list[tuple[float, Optional[int]]]:
        p = "ABCDE".index(port.upper())
        out_list = []
        prev = "unset"
        for t, pp, out, oe in self.port_log:
            if pp != p:
                continue
            level = ((out >> bit) & 1) if (oe >> bit) & 1 else None
            if level != prev:
                if t >= since_us:
                    out_list.append((t, level))
                prev = level
        return out_list

    def cpucs_at(self, t_us: float) -> int:
        v = 0x02
        for t, val, _ in self.cpucs_log:
            if t > t_us:
                break
            v = val
        return v

    def coverage(self) -> set[int]:
        c = self.L.fx2_cov(self.m)
        s = set()
        for i in range(8192):
            b = c[i]
            if b:
                for j in range(8):
                    if b & (1 << j):
                        s.add(i * 8 + j)
        return s


class _ControlState:
    def __init__(self, bench: Bench, is_in: bool, wLength: int, payload: bytes):
        self.b = bench
        self.is_in = is_in
        self.wLength = wLength
        self.payload = payload
        self.sent = 0
        self.data = bytearray()
        self.data_done = wLength == 0
        self.finished = False
        self.result = "ok"
        self.note = ""

    def on_attention(self, reason: int):
        b = self.b
        x = b.x
        if self.finished:
            return
        if reason & A_EP0CS and x[0xE6A0] & 0x01:
            self.result = "stall"
            self.finished = True
            return
        if reason & A_SUDPTR and self.is_in and not self.data_done:
            addr = (x[0xE6B3] << 8) | x[0xE6B4]
            if x[0xE6B5] & 1:
                dtype = x[(addr + 1) & 0xFFFF]
                if dtype in (2, 7):
                    n = x[(addr + 2) & 0xFFFF] | (x[(addr + 3) & 0xFFFF] << 8)
                else:
                    n = x[addr]
                n = min(n, self.wLength)
                self.data += bytes(x[(addr + i) & 0xFFFF] for i in range(n))
                self.data_done = True
        if reason & A_EP0BCL:
            if self.is_in and not self.data_done:
                n = x[0xE68B] | ((x[0xE68A] & 0x7F) << 8)
                n = min(n, 64)
                self.data += bytes(x[0xE740 + i] for i in range(n))
                if n < 64 or len(self.data) >= self.wLength:
                    self.data_done = True
                    if len(self.data) > self.wLength:
                        del self.data[self.wLength:]
                b.L.fx2_irq(b.m, 0xE65F, 0x01)          # EP0IN
            elif not self.is_in and not self.data_done:
                chunk = self.payload[self.sent:self.sent + 64]
                for i, v in enumerate(chunk):
                    x[0xE740 + i] = v
                x[0xE68A] = 0
                x[0xE68B] = len(chunk)
                self.sent += len(chunk)
                self.data += chunk
                if self.sent >= len(self.payload):
                    self.data_done = True
                b.L.fx2_irq(b.m, 0xE65F, 0x02)          # EP0OUT
        if reason & A_HSNAK:
            if not self.data_done and not self.is_in:
                self.note = "status stage acknowledged before the data stage was accepted"
                self.data_done = True
            if self.data_done:
                self.finished = True
            else:
                self.hsnak_cleared = True
        if getattr(self, "hsnak_cleared", False) and self.data_done:
            self.finished = True
