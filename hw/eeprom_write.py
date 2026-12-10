"""Write a whole boot-EEPROM image to a PoleMaster, in an order that keeps it bootable.

    python hw/eeprom_write.py read                   # read the EEPROM twice and save it; writes nothing
    python hw/eeprom_write.py plan  IMAGE            # what `write` would do now; writes nothing
    python hw/eeprom_write.py write IMAGE --yes      # write IMAGE

IMAGE is a file of at most 256 bytes; EEPROM bytes past its end are kept. It is either the
MIDI starter's image for this camera (`starter/mkc2.py --eeprom BACKUP -o IMAGE`) or this
camera's own full backup, to put it back to stock. Writing needs the owner's go-ahead.
Run once on a camera (2026-12-10): it stopped at the first bytes, which the chip
acknowledged but did not store, most likely because it is write-protected; nothing changed
(starter/README.md, hw/INCIDENT-2026-12-10.md).

The order (plan()):

1. If byte 0 is C2 now and anything else has to change, byte 0 becomes C0 first. From then
   on the camera boots as the stock loader, whatever bytes 8-255 hold (TRM 3.4.2: a C0
   load reads only bytes 0-7).
2. Every other byte that differs, in address order. Each run is read back before the next.
3. The whole EEPROM is read back twice, and bytes 1-255 must match the image.
4. Byte 0 last (C0 to C2 for the starter), then the whole EEPROM is read back twice again.

So a stop anywhere (an error, the cable, the Mac) leaves the old contents, the new ones, or
a C0 header with the camera's own USB ID, which boots as the stock loader. Running the same
command again then finishes the job: the plan is always made from a fresh read. Only an
interrupted write of byte 0 itself can leave a value that is neither C0 nor C2; the chip
then boots with no EEPROM, as 04B4:8613, and this tool takes it from there too.

It refuses an image that would change the camera's USB ID (bytes 1-6) or its own bytes at
0x10-0x27 (model, sub-model, GUID), whose byte 0 is not C0 or C2, whose configuration byte
(byte 7) is anything but 00 or 01 (bit 6, DISCON, would keep the chip off the bus), or
whose C2 records the chip would not load (records past the end, no final CPUCS record,
addresses a C2 load cannot reach).

The EEPROM is reached through the helper (starter/helper.c, `make helper`): libfx2's
boot-cypress firmware, loaded into RAM with the chip's own 0xA0 request, which answers
Cypress's 0xA2 EEPROM request. It writes one byte per EEPROM write cycle. The helper is
loaded into a camera that shows up as one of:

- the stock loader (1618:0940, vendor-class interfaces): a stock camera after a 30 s unplug;
- the MIDI starter (1618:0940, audio-class interfaces): 0xA0 works there, as the Android
  app's load showed on 2026-12-10 (hw/INCIDENT-2026-12-10.md). This is how a camera with
  the starter goes back to stock over USB;
- the bare chip (04B4:8613, nonzero bcdDevice): booted with no usable EEPROM header;
- the helper itself (04B4:8613, bcdDevice 0000), already loaded.

Anything else (OpenPole, QHY's firmware, the PTP test) is refused: unplug for 30 s first.
After a write the new contents take effect at the next power-on: unplug for 30 s.

Nothing here sends CB or B4, the EEPROM requests of QHY's firmware and OpenPole. Every step
prints JSON and appends it to hw/recordings/results.jsonl; reads are saved as
hw/recordings/eeprom_<when>_<time>.bin.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "recordings"
HELPER_HEX = ROOT / "build" / "eeprom-helper.hex"
HELPER = (0x04B4, 0x8613)
HELPER_PRODUCT = "FX2 series Cypress-class bootloader"

SIZE = 256
C0, C2 = 0xC0, 0xC2
USB_ID = slice(1, 7)                 # VID, PID, DID
CONFIG = 7                           # bit 0: 400 kHz I2C; bit 6: DISCON
IDENTITY = slice(0x10, 0x28)         # model, sub-model, GUID: this camera's own bytes
REQ_EEPROM = 0xA2                    # Cypress: chip 0x50, 1-byte addresses
CHUNK = 64


class Refused(ValueError):
    """The image is not one this tool will write to this EEPROM."""


class WriteError(RuntimeError):
    """The EEPROM did not read back as written. Nothing further was written."""


# --- what to write, and in which order (no USB) -------------------------------------------

def c2_records(image: bytes) -> list[tuple[int, bytes]]:
    """The records a C2 load would copy (TRM 3.4.3), or Refused. Mirrors the bench's
    c2_image: a 10-bit length and a start address, the last record loads 00 into CPUCS."""
    recs = []
    i = 8
    while True:
        if i + 4 > len(image):
            raise Refused("C2 records run past the end of the EEPROM")
        last = bool(image[i] & 0x80)
        n = ((image[i] & 0x03) << 8) | image[i + 1]
        addr = (image[i + 2] << 8) | image[i + 3]
        data = bytes(image[i + 4:i + 4 + n])
        if len(data) != n:
            raise Refused("the C2 record at 0x%02X runs past the end of the EEPROM" % i)
        if last:
            if (n, addr, data) != (1, 0xE600, b"\x00"):
                raise Refused("the last C2 record must load 00 into CPUCS")
            return recs
        if not all(a < 0x4000 or 0xE000 <= a < 0xE200 for a in (addr, addr + n - 1)):
            raise Refused("a C2 record loads 0x%04X, outside the RAM a C2 load reaches" % addr)
        recs.append((addr, data))
        i += 4 + n


def check(current: bytes, image: bytes) -> bytes:
    """The 256 bytes the EEPROM will hold after writing `image` over `current`."""
    current, image = bytes(current), bytes(image)
    if len(current) != SIZE:
        raise Refused("need a full read of the EEPROM (%d bytes), got %d" % (SIZE, len(current)))
    if not 8 <= len(image) <= SIZE:
        raise Refused("the image is %d bytes; it must be 8 to %d" % (len(image), SIZE))
    target = bytearray(current)
    target[:len(image)] = image
    if target[0] not in (C0, C2):
        raise Refused("byte 0 of the image is %02X: only C0 or C2" % target[0])
    if target[CONFIG] not in (0x00, 0x01):
        raise Refused("configuration byte %02X: only 00 or 01 (DISCON would keep the chip off "
                      "the bus)" % target[CONFIG])
    if current[0] in (C0, C2) and target[USB_ID] != current[USB_ID]:
        raise Refused("the image changes the USB ID (bytes 1-6: %s now, %s in the image)"
                      % (current[USB_ID].hex(" "), bytes(target[USB_ID]).hex(" ")))
    if target[IDENTITY] != current[IDENTITY]:
        raise Refused("the image changes this camera's own bytes at 0x10-0x27 (model, GUID): "
                      "it is another camera's, or this EEPROM is damaged there")
    if target[0] == C2:
        c2_records(bytes(target))
    return bytes(target)


def runs(addrs: list[int]) -> list[tuple[int, int]]:
    """Consecutive addresses as (start, length) runs of at most CHUNK bytes."""
    out: list[list[int]] = []
    for a in addrs:
        if out and a == out[-1][0] + out[-1][1] and out[-1][1] < CHUNK:
            out[-1][1] += 1
        else:
            out.append([a, 1])
    return [(a, n) for a, n in out]


def plan(current: bytes, target: bytes) -> list[tuple[int, bytes]]:
    """The writes, in order, as (address, bytes). Byte 0 is only ever written on its own:
    C0 first if it is C2 now and anything else changes, and its final value last."""
    rest = [a for a in range(1, SIZE) if current[a] != target[a]]
    steps: list[tuple[int, bytes]] = []
    first = current[0]
    if rest and first == C2:
        steps.append((0, bytes([C0])))
        first = C0
    steps += [(a, bytes(target[a:a + n])) for a, n in runs(rest)]
    if target[0] != first:
        steps.append((0, bytes([target[0]])))
    return steps


# --- the helper's EEPROM request ---------------------------------------------------------

class Helper:
    """0xA2 to the running helper, CHUNK bytes per control transfer. ctrl_in(req, addr, n)
    returns the bytes read; ctrl_out(req, addr, data) raises if the helper stalls."""

    def __init__(self, ctrl_in: Callable[[int, int, int], bytes],
                 ctrl_out: Callable[[int, int, bytes], None]):
        self.ctrl_in, self.ctrl_out = ctrl_in, ctrl_out

    def read(self, addr: int, n: int) -> bytes:
        out = b""
        while len(out) < n:
            k = min(CHUNK, n - len(out))
            got = bytes(self.ctrl_in(REQ_EEPROM, addr + len(out), k))
            if len(got) != k:
                raise WriteError("asked for %d bytes at 0x%02X, got %d" % (k, addr + len(out), len(got)))
            out += got
        return out

    def write(self, addr: int, data: bytes):
        for off in range(0, len(data), CHUNK):
            self.ctrl_out(REQ_EEPROM, addr + off, bytes(data[off:off + CHUNK]))

    def read_all(self) -> bytes:
        """The whole EEPROM, read twice; the two reads must agree."""
        a, b = self.read(0, SIZE), self.read(0, SIZE)
        if a != b:
            diff = [i for i in range(SIZE) if a[i] != b[i]]
            raise WriteError("two reads of the EEPROM differ at %s" % ", ".join("0x%02X" % i for i in diff[:8]))
        return a


def write_image(link: Helper, image: bytes, log: Callable[[str, dict], None] = lambda s, d: None) -> dict:
    """Write `image` as plan() says, reading back as it goes. Raises Refused before writing
    anything, or WriteError at the first read-back that does not match."""
    before = link.read_all()
    target = check(before, image)
    steps = plan(before, target)
    log("plan", {"before": before.hex(), "target": target.hex(), "steps": describe(steps)})
    for i, (addr, data) in enumerate(steps):
        if addr == 0 and i == len(steps) - 1:
            now = link.read_all()
            bad = [a for a in range(1, SIZE) if now[a] != target[a]]
            if bad:
                raise WriteError("before the last write of byte 0, bytes %s do not match the image"
                                 % ", ".join("0x%02X" % a for a in bad[:8]))
            log("checked", {"bytes_1_255": "match", "byte_0": "%02X" % now[0]})
        link.write(addr, data)
        got = link.read(addr, len(data))
        if got != data:
            raise WriteError("step %d: wrote %s at 0x%02X, read back %s" % (i + 1, data.hex(" "), addr, got.hex(" ")))
        log("wrote", {"step": i + 1, "of": len(steps), "addr": "0x%02X" % addr, "bytes": len(data)})
    after = link.read_all()
    if after != target:
        bad = [a for a in range(SIZE) if after[a] != target[a]]
        raise WriteError("after writing, bytes %s do not match the image" % ", ".join("0x%02X" % a for a in bad[:8]))
    return {"before": before, "after": after, "steps": steps}


def describe(steps: list[tuple[int, bytes]]) -> list[str]:
    return ["0x%02X-0x%02X (%d byte%s)%s" % (a, a + len(d) - 1, len(d), "" if len(d) == 1 else "s",
                                             ": %02X" % d[0] if a == 0 else "") for a, d in steps]


# --- on the camera (USB) -------------------------------------------------------------------

def _usb():
    sys.path.insert(0, str(HERE))
    import pmhw as P  # noqa: E402
    return P


def emit(step: str, result: dict):
    result = {"step": "eeprom-" + step, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), **result}
    print(json.dumps(result, indent=1, default=str), flush=True)
    OUT.mkdir(exist_ok=True)
    with open(OUT / "results.jsonl", "a") as f:
        f.write(json.dumps(result, default=str) + "\n")


def camera_state() -> tuple[str, str]:
    """What the camera is now: stock, starter, bare, helper, other or none, and a detail."""
    P = _usb()
    found = []
    with P.usb1.USBContext() as c:
        for d in c.getDeviceIterator(skip_on_error=True):
            vp = (d.getVendorID(), d.getProductID())
            name = "%04x:%04x" % vp
            if vp == P.STOCK:
                cls = [s.getClass() for cfg in d.iterConfigurations()
                       for i in cfg.iterInterfaces() for s in i.iterSettings()][:4]
                if cls and all(x == 255 for x in cls):
                    found.append(("stock", "%s classes %s" % (name, cls)))
                elif cls and all(x == 1 for x in cls):
                    found.append(("starter", "%s classes %s" % (name, cls)))
                else:
                    found.append(("other", "%s classes %s" % (name, cls)))
            elif vp == HELPER:
                bcd = d.getbcdDevice()
                found.append(("helper" if bcd == 0 else "bare", "%s bcdDevice %04x" % (name, bcd)))
            elif vp in (P.QHY, P.OPENPOLE):
                found.append(("other", name))
    if not found:
        return "none", "no PoleMaster on the bus"
    if len(found) > 1:
        return "other", "more than one camera on the bus: %s" % [f[1] for f in found]
    return found[0]


def open_helper(helper_hex: Path = HELPER_HEX):
    """Load the helper if it is not running yet, and open it. Returns a usb1 handle."""
    P = _usb()
    state, detail = camera_state()
    loaded = None
    if state in ("stock", "starter", "bare"):
        if not Path(helper_hex).exists():
            sys.exit("%s not built: run `make helper`" % helper_hex)
        loaded = P.load_firmware(helper_hex, loader=HELPER if state == "bare" else P.STOCK)
        loaded.pop("released_at", None)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 10 and camera_state()[0] != "helper":
            time.sleep(0.1)
    elif state != "helper":
        emit("open", {"ok": False, "state": state, "detail": detail,
                      "note": "unplug the camera for 30 s and plug it back in"})
        raise SystemExit(1)
    now, now_detail = camera_state()
    h = P.context().openByVendorIDAndProductID(*HELPER) if now == "helper" else None
    product = None
    if h is not None:
        try:
            product = h.getProduct()
        except Exception:  # noqa: BLE001
            product = None
    ok = h is not None and product == HELPER_PRODUCT
    emit("open", {"ok": ok, "was": state, "was_detail": detail, "now": now_detail,
                  "load": loaded, "product": product})
    if not ok:
        raise SystemExit("the helper did not come up: unplug the camera for 30 s")
    return h


def usb_link(h) -> Helper:
    def ctrl_in(req, addr, n):
        return h.controlRead(0xC0, req, addr, 0, n, timeout=2000)

    def ctrl_out(req, addr, data):
        h.controlWrite(0x40, req, addr, 0, data, timeout=5000)
    return Helper(ctrl_in, ctrl_out)


def save(data: bytes, when: str) -> Path:
    OUT.mkdir(exist_ok=True)
    p = OUT / ("eeprom_%s_%s.bin" % (when, time.strftime("%Y%m%d-%H%M%S")))
    p.write_bytes(data)
    return p


def dump(data: bytes) -> list[str]:
    return ["%02x: %s" % (i, data[i:i + 16].hex(" ")) for i in range(0, len(data), 16)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("read", "plan", "write"))
    ap.add_argument("image", nargs="?", help="the image to write (plan, write)")
    ap.add_argument("--yes", action="store_true", help="really write (write)")
    ap.add_argument("--helper", default=str(HELPER_HEX), help="helper firmware (default: %(default)s)")
    a = ap.parse_args(argv)
    if a.action != "read" and not a.image:
        ap.error("%s needs IMAGE" % a.action)
    image = Path(a.image).read_bytes() if a.image else b""
    link = usb_link(open_helper(Path(a.helper)))
    current = link.read_all()
    saved = save(current, "before" if a.action == "write" else "read")
    if a.action == "read":
        emit("read", {"ok": True, "saved": saved, "dump": dump(current)})
        return 0
    try:
        target = check(current, image)
    except Refused as e:
        emit(a.action, {"ok": False, "refused": str(e), "saved": saved})
        return 1
    steps = plan(current, target)
    if a.action == "plan" or not a.yes:
        emit("plan", {"ok": True, "saved": saved, "image": a.image, "changes": len(steps),
                      "steps": describe(steps),
                      "note": "nothing written" + ("" if a.action == "plan" else ": add --yes to write")})
        return 0
    try:
        r = write_image(link, image, log=lambda s, d: emit("write-" + s, d))
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "saved_before": saved,
               "note": "run the same command again to finish (after a 30 s unplug if the "
                       "camera has gone)"}
        try:
            after = link.read_all()
            res.update(saved_after=save(after, "after"), byte_0="%02X" % after[0])
        except Exception as e2:  # noqa: BLE001
            res["read_after"] = "failed: %s" % e2
        emit("write", res)
        return 1
    emit("write", {"ok": True, "steps": len(r["steps"]), "saved_before": saved,
                   "saved_after": save(r["after"], "after"), "byte_0": "%02X" % r["after"][0],
                   "note": "unplug the camera for 30 s: the new contents take effect at power-on"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
