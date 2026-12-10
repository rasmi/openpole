#!/usr/bin/env python3
"""mkc2: build the MIDI starter's boot EEPROM image (starter/README.md).

    python3 starter/mkc2.py build/starter.ihx --eeprom camera-eeprom.bin -o starter-eeprom.bin
    python3 starter/mkc2.py build/starter.ihx --ram-hex starter-ram.hex

camera-eeprom.bin is a read of the camera's own EEPROM (at least its first 0x28 bytes).
The image keeps that EEPROM's USB ID and its bytes 0x10-0x27 (model, sub-model, GUID)
at the same offsets. This only builds a file: nothing here writes to a camera.

--ram-hex instead writes a RAM image for trying the starter without touching the
EEPROM: loaded with 0xA0 into a stock camera and released, a small shim at 0x3F00 does
what a C2 boot does for the starter (RENUM=1, then a reconnect) and jumps to it.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

EEPROM_SIZE = 256
KEPT = slice(0x10, 0x28)            # EEPROM bytes the image must leave as they were
END_RECORD = bytes([0x80, 0x01, 0xE6, 0x00, 0x00])
DEVICE_DESCRIPTOR_HEAD = bytes([18, 1, 0x00, 0x02, 0, 0, 0, 64])


def read_ihx(text: str) -> dict[int, int]:
    mem: dict[int, int] = {}
    base = 0
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith(":"):
            continue
        b = bytes.fromhex(line[1:])
        if sum(b) & 0xFF:
            raise ValueError("bad checksum: " + line)
        n, addr, typ = b[0], (b[1] << 8) | b[2], b[3]
        if typ == 0:
            for i in range(n):
                mem[base + addr + i] = b[4 + i]
        elif typ == 4:
            base = ((b[4] << 8) | b[5]) << 16
        elif typ == 1:
            break
    return mem


def build(starter_ihx: str, original: bytes, size: int = EEPROM_SIZE) -> bytes:
    """The EEPROM image for a camera whose EEPROM currently holds `original`."""
    original = bytes(original)
    if len(original) < KEPT.stop:
        raise ValueError("need at least the first 0x%02X bytes of the camera's EEPROM" % KEPT.stop)
    if original[0] not in (0xC0, 0xC2):
        raise ValueError("the camera's EEPROM does not start with C0 or C2: refusing")
    mem = read_ihx(starter_ihx)
    low = sorted(a for a in mem if a < 0x100)
    high = sorted(a for a in mem if a >= 0x100)
    if low != [0, 1, 2] or mem[0] != 0x02:
        raise ValueError("expected exactly 'ljmp start' at 0x0000")
    base = high[0]
    if high != list(range(base, base + len(high))):
        raise ValueError("the starter above 0x0100 must be one contiguous block")
    rec1 = bytearray(mem[a] for a in high)
    if rec1[4:28] != b"\xFF" * 24:
        raise ValueError("expected the 24 'kept' placeholder bytes (0xFF) at record 1 + 4")
    rec1[4:28] = original[KEPT]

    usb_id = original[1:7]                    # VID, PID, DID, little-endian
    d = bytes(rec1).find(DEVICE_DESCRIPTOR_HEAD)
    if d < 0:
        raise ValueError("device descriptor not found")
    if (base + d) % 2:
        raise ValueError("device descriptor is not word-aligned")
    if bytes(rec1[d + 8:d + 14]) != usb_id:
        raise ValueError("the starter's device descriptor reports %s, the camera %s"
                         % (bytes(rec1[d + 8:d + 14]).hex(), usb_id.hex()))

    config = original[7] & 0x01               # keep the I2C speed; never DISCON
    image = bytearray([0xC2]) + usb_id + bytes([config])
    image += bytes([len(rec1) >> 8, len(rec1) & 0xFF, base >> 8, base & 0xFF]) + rec1
    image += bytes([0x00, 0x03, 0x00, 0x00]) + bytes(mem[a] for a in low)
    image += END_RECORD
    if image[KEPT] != original[KEPT]:
        raise ValueError("layout error: EEPROM 0x10-0x27 would change")
    if len(image) > size:
        raise ValueError("image is %d bytes; the EEPROM holds %d" % (len(image), size))
    return bytes(image)


SHIM_BASE = 0x3F00


def shim(start: int) -> bytes:
    """Stands in for the C2 boot when the starter is loaded into RAM with 0xA0."""
    return bytes([
        0x90, 0xE6, 0x80,                   # mov  dptr,#USBCS
        0x74, 0x0A,                         # mov  a,#(DISCON|RENUM)
        0xF0,                               # movx @dptr,a       off the bus; firmware answers
        0x7E, 200,                          # mov  r6,#200
        0x7F, 250,                          # 1$: mov r7,#250
        0xDF, 0xFE,                         # 2$: djnz r7,2$     about 50 ms at 12 MHz
        0xDE, 0xFA,                         # djnz r6,1$
        0x74, 0x02,                         # mov  a,#RENUM
        0xF0,                               # movx @dptr,a       back on the bus
        0x02, start >> 8, start & 0xFF,     # ljmp start
    ])


def ram_image(starter_ihx: str) -> dict[int, int]:
    """The starter as RAM contents for a 0xA0 load, with the shim as reset vector."""
    mem = read_ihx(starter_ihx)
    if [a for a in mem if a < 0x100] != [0, 1, 2] or mem[0] != 0x02:
        raise ValueError("expected exactly 'ljmp start' at 0x0000")
    if any(a >= SHIM_BASE for a in mem):
        raise ValueError("the starter reaches the shim at 0x%04X" % SHIM_BASE)
    start = (mem[1] << 8) | mem[2]
    for i, v in enumerate(shim(start)):
        mem[SHIM_BASE + i] = v
    mem[1], mem[2] = SHIM_BASE >> 8, SHIM_BASE & 0xFF
    return mem


# --- what an app sends (starter.asm's protocol) -----------------------------------------

STARTER_BASE = 0x3E00               # the firmware must end below this


def check_sums(data: bytes) -> tuple[int, int]:
    """The starter's running sums over the bytes it took: s1 += byte, s2 += s1 (mod 256)."""
    s1 = s2 = 0
    for d in data:
        s1 = (s1 + d) & 0xFF
        s2 = (s2 + s1) & 0xFF
    return s1, s2


def midi_messages(firmware: bytes) -> list[list[int]]:
    """Everything an app sends to load and start the firmware, as MIDI messages: one
    channel-1 pitch bend per byte (data 1 = bits 0-6, data 2 = bit 7), then the go
    message, a channel-16 pitch bend that carries s2 the same way."""
    if len(firmware) >= STARTER_BASE:
        raise ValueError("the firmware reaches 0x%04X: it would overwrite the starter" % len(firmware))
    s2 = check_sums(firmware)[1]
    return [[0xE0, v & 0x7F, v >> 7] for v in firmware] + [[0xEF, s2 & 0x7F, s2 >> 7]]


def to_ihx(mem: dict[int, int]) -> str:
    lines = []
    addrs = sorted(mem)
    i = 0
    while i < len(addrs):
        a = addrs[i]
        row = [mem[a]]
        while i + len(row) < len(addrs) and addrs[i + len(row)] == a + len(row) and len(row) < 16:
            row.append(mem[a + len(row)])
        rec = bytes([len(row), a >> 8, a & 0xFF, 0]) + bytes(row)
        lines.append(":" + (rec + bytes([(-sum(rec)) & 0xFF])).hex().upper())
        i += len(row)
    lines.append(":00000001FF")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ihx", help="assembled starter (build/starter.ihx)")
    ap.add_argument("--eeprom", help="read of the camera's EEPROM")
    ap.add_argument("-o", "--output")
    ap.add_argument("--ram-hex", help="write a RAM image for a 0xA0 load instead (no EEPROM image)")
    ap.add_argument("--size", type=int, default=EEPROM_SIZE, help="EEPROM size in bytes (default 256)")
    a = ap.parse_args(argv)
    if a.ram_hex:
        try:
            mem = ram_image(Path(a.ihx).read_text())
        except ValueError as e:
            print("mkc2: " + str(e), file=sys.stderr)
            return 1
        Path(a.ram_hex).write_text(to_ihx(mem))
        print("%s: %d bytes of RAM, shim at 0x%04X" % (a.ram_hex, len(mem), SHIM_BASE))
        return 0
    if not (a.eeprom and a.output):
        ap.error("--eeprom and -o are needed for an EEPROM image")
    try:
        image = build(Path(a.ihx).read_text(), Path(a.eeprom).read_bytes(), a.size)
    except ValueError as e:
        print("mkc2: " + str(e), file=sys.stderr)
        return 1
    Path(a.output).write_bytes(image)
    print("%s: %d of %d bytes, USB ID %02x%02x:%02x%02x, EEPROM 0x10-0x27 kept"
          % (a.output, len(image), a.size, image[2], image[1], image[4], image[3]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
