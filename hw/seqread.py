"""Read back the MT9M034 sequencer program that D1 A0 loads, and compare it with what
init_seq.c writes. Sets the sequencer access pointer (0x3088) with one BB write, then
reads 0x3086 one word at a time (each read advances the pointer). Changes nothing else.

    python hw/seqread.py out.json
"""
import json, re, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pmhw as P  # noqa: E402

src = (Path(__file__).resolve().parent.parent / "firmware/src/init_seq.c").read_text()
pairs = [(int(a, 16), int(b, 16)) for a, b in re.findall(r"\{0x([0-9A-Fa-f]{4}), 0x([0-9A-Fa-f]{4})\}", src)]
start = next(v for r, v in pairs if r == 0x3088)
want = [v for r, v in pairs if r == 0x3086]

cam = P.Camera()
assert cam.id == P.OPENPOLE
cam.vout(0xBB, 0, 0x3088, start.to_bytes(2, "big"))
got = [int.from_bytes(cam.vin(0xB7, 0, 0x3086, 2), "big") for _ in want]
cam.h.releaseInterface(0); cam.h.close()

bad = [i for i, (w, g) in enumerate(zip(want, got)) if w != g]
# if words were skipped, the read-back matches the program shifted by k
shift = {k: sum(1 for i in range(len(got) - k) if got[i] == want[i + k]) for k in range(0, 9)}
res = {"time": time.strftime("%H:%M:%S"), "words": len(want), "mismatches": len(bad),
       "first_mismatch": bad[0] if bad else None,
       "first_mismatches": [(i, f"{want[i]:04X}", f"{got[i]:04X}") for i in bad[:12]],
       "matches_if_shifted_by": shift, "got": [f"{g:04X}" for g in got]}
Path(sys.argv[1]).write_text(json.dumps(res))
print(json.dumps({k: v for k, v in res.items() if k != "got"}, indent=1))
