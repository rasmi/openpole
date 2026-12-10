"""Read, and if asked restore, a PoleMaster's boot EEPROM header.

For a camera that no longer enumerates: plug it in with the EEPROM held off the I2C
bus for the first second, so the FX2 boots with no EEPROM and shows up as 04B4:8613.
Then run:

    python hw/recover.py dump  [HELPER.hex]            # reads the EEPROM, changes nothing
    python hw/recover.py restore [HELPER.hex]          # writes bytes 0-7 back to stock

HELPER is the EEPROM helper, build/eeprom-helper.hex by default (`make helper`; see
starter/helper.c): libfx2's boot-cypress firmware (0BSD), built to re-enumerate. It goes
into RAM only and answers Cypress's standard EEPROM request (0xA2, 1-byte addresses, chip
0x50; 0xA9 for 0x51). It is loaded as hw/eeprom_write.py loads it, so the camera may also
be the stock loader or the running MIDI starter.

`restore` puts back only the header. To put back a whole EEPROM from a full backup (for
example to take the MIDI starter off), use `python hw/eeprom_write.py write BACKUP --yes`,
which writes in an order that keeps the camera bootable throughout.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eeprom_write as W  # noqa: E402

# Bytes 0-7 as read from this unit on 2026-12-08 before it stopped enumerating:
# C0 boot record, VID 1618, PID 0940, DID 0000, config 00.
STOCK_HEADER = bytes.fromhex("c018164009000000")
OUT = Path(__file__).resolve().parent / "recordings"


def open_helper(hex_path):
    return W.open_helper(Path(hex_path))


def read(h, chip_db: bool, n: int) -> bytes:
    req = 0xA9 if chip_db else 0xA2
    out = b""
    for off in range(0, n, 64):
        out += bytes(h.controlRead(0xC0, req, off, 0, 64, timeout=2000))
    return out


def dump(hex_path):
    h = open_helper(hex_path)
    res = {}
    for db in (False, True):
        try:
            res[db] = read(h, db, 256)
        except Exception as e:  # noqa: BLE001
            res[db] = None
            print(f"chip 0x{0x51 if db else 0x50:02x}: no answer ({e})")
    OUT.mkdir(exist_ok=True)
    for db, data in res.items():
        if data is not None:
            name = OUT / f"eeprom_{'0x51' if db else '0x50'}_{time.strftime('%Y%m%d-%H%M%S')}.bin"
            name.write_bytes(data)
            print(f"chip 0x{0x51 if db else 0x50:02x} -> {name}")
            for i in range(0, 64, 16):
                print(f"  {i:02x}: {data[i:i + 16].hex(' ')}")
    return h, res


def restore(hex_path):
    h, res = dump(hex_path)
    cur = res.get(False)
    if cur is None:
        sys.exit("cannot read the EEPROM at 0x50; not writing anything")
    if cur[:8] == STOCK_HEADER:
        print("header already matches the stock values; nothing written")
        return
    print(f"header now:  {cur[:8].hex(' ')}\nwriting:     {STOCK_HEADER.hex(' ')}")
    h.controlWrite(0x40, 0xA2, 0, 0, STOCK_HEADER, timeout=5000)
    time.sleep(0.1)
    after = read(h, False, 64)
    print(f"header after: {after[:8].hex(' ')}", "OK" if after[:8] == STOCK_HEADER else "MISMATCH")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in ("dump", "restore"):
        sys.exit(__doc__)
    {"dump": dump, "restore": restore}[sys.argv[1]](sys.argv[2] if len(sys.argv) == 3 else W.HELPER_HEX)
