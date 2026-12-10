"""Decode the unplug-timing probe's RAM (starter/probe.c) after a short unplug.

The host reads all 16 KB with 0xA0 (CPU held in reset) and calls decode(ram). A short
unplug flips about 2% of RAM's bits at random, so: the run number and the SUSP record
are majority votes over their copies, and a tape entry counts as written if its first two
bytes are within FLIP_TOLERANCE bits of what that entry would hold.
"""
from __future__ import annotations

ST, SUSPC, HDRC, TAPE = 0x0E00, 0x0E40, 0x0EC0, 0x1000
FINE, ENTRIES, RUN0 = 2048, 3072, 0x5A
FLIP_TOLERANCE = 2


def vote(chunks: list[bytes]) -> bytes:
    """Bitwise majority of equal-length byte strings."""
    n = len(chunks)
    out = bytearray(len(chunks[0]))
    for i in range(len(out)):
        for bit in range(8):
            if sum((c[i] >> bit) & 1 for c in chunks) * 2 > n:
                out[i] |= 1 << bit
    return bytes(out)


def copies(ram: bytes, base: int, count: int, size: int = 4) -> list[bytes]:
    return [ram[base + i * size:base + (i + 1) * size] for i in range(count)]


def flips(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def entry_us(k: int, a: int, b: int) -> int | None:
    """Microseconds since the last SOF that entry k holds (None: saturated fine entry)."""
    if k < FINE:
        return None if (a, b) == (0xFF, 0xFF) else a << 8 | b
    return a * 65536 + b * 256


def decode(ram: bytes) -> dict:
    hdr = vote(copies(ram, HDRC, 16))
    run = hdr[1]
    susp = vote(copies(ram, SUSPC, 32))
    st = ram[ST:ST + 16]
    written = []
    for k in range(ENTRIES):
        e = ram[TAPE + 4 * k:TAPE + 4 * k + 4]
        if flips(e[0], run) + flips(e[1], (k & 0xFF) ^ 0xA5) <= FLIP_TOLERANCE:
            written.append((k, entry_us(k, e[2], e[3])))
    ks = [k for k, _ in written]
    # the tape is written from entry 0 up without gaps: its end is the last entry with at
    # least 6 of the 8 entries up to it written (a lone stray match is not an end)
    end = None
    kset = set(ks)
    for k in reversed(ks):
        if sum((j in kset) for j in range(max(0, k - 7), k + 1)) >= min(6, k + 1):
            end = k
            break
    # time per fine entry: the median step between neighbouring fine entries
    fine = {k: us for k, us in written if k < FINE and us is not None}
    steps = sorted(fine[k] - fine[k - 1] for k in fine if k - 1 in fine)
    fine_step = steps[len(steps) // 2] if steps else None
    last_us = None
    if end is not None:
        # the end's time as each of the last 12 entries of its phase predicts it (its own
        # time plus one step per entry after it); the median, so that a flipped time byte
        # in a few of them does not decide it
        step = 4096 if end >= FINE else fine_step
        same = [(k, us) for k, us in written
                if end - 12 <= k <= end and us is not None and (k >= FINE) == (end >= FINE)]
        if step is not None and same:
            preds = sorted(us + (end - k) * step for k, us in same)
            last_us = preds[len(preds) // 2]
    susp_seen = susp[0] == run and any(susp)
    res = {
        "header_ok": hdr[0] == 0x3C and hdr[2] == (~run & 0xFF) and hdr[3] == 0xC3,
        "run": run, "runs_before": (run - RUN0) & 0xFF,
        "status_magic": st[:4].decode("latin-1"),
        "sof_count_maybe": int.from_bytes(st[4:8], "little"),
        "entries_written": len(ks), "tape_end_entry": end,
        "tape_end_us_after_last_sof": last_us,
        "tape_full": end is not None and end >= ENTRIES - 1,
        "susp_seen": susp_seen,
        "susp_us_after_last_sof": (susp[1] * 65536 + (susp[2] << 8 | susp[3])) if susp_seen else None,
        "first_entry_us": written[0][1] if written else None,
        "us_per_fine_entry": fine_step,
    }
    if any(susp) and susp[0] != run:
        res["susp_of_an_earlier_run"] = {"run": susp[0],
                                         "us_after_last_sof": susp[1] * 65536 + (susp[2] << 8 | susp[3])}
    if end is not None and end < FINE:
        res["fine_entries_us"] = [us for k, us in written if end - 8 <= k <= end]
    return res
