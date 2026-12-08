"""Read, and if asked restore, a PoleMaster's boot EEPROM header.

For a camera that no longer enumerates: plug it in with the EEPROM held off the I2C
bus for the first second, so the FX2 boots with no EEPROM and shows up as 04B4:8613.
Then run:

    python hw/recover.py dump  HELPER.ihex            # reads the EEPROM, changes nothing
    python hw/recover.py restore HELPER.ihex          # writes bytes 0-7 back to stock

HELPER is libfx2's boot-cypress firmware (0BSD), built from the libfx2 checkout the
Makefile fetches: `make -C build/libfx2-src/firmware/library` then
`make -C build/libfx2-src/firmware/boot-cypress`. It goes into RAM only and answers
Cypress's standard EEPROM request (0xA2, 1-byte addresses, chip 0x50; 0xA9 for 0x51).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pmhw as P  # noqa: E402

# Bytes 0-7 as read from this unit on 2026-12-08 before it stopped enumerating:
# C0 boot record, VID 1618, PID 0940, DID 0000, config 00.
STOCK_HEADER = bytes.fromhex("c018164009000000")
OUT = Path(__file__).resolve().parent / "recordings"


def open_helper(hex_path):
    found = P.wait_for([P.CYPRESS], 30)
    if not found:
        sys.exit("no 04b4:8613 device: the FX2 did not boot without its EEPROM")
    print("found 04b4:8613; loading helper into RAM")
    print(P.load_firmware(hex_path, loader=P.CYPRESS))
    time.sleep(0.5)
    h = P.context().openByVendorIDAndProductID(*P.CYPRESS)
    if h is None:
        sys.exit("helper loaded but the device is gone")
    return h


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
    if len(sys.argv) != 3 or sys.argv[1] not in ("dump", "restore"):
        sys.exit(__doc__)
    {"dump": dump, "restore": restore}[sys.argv[1]](sys.argv[2])
