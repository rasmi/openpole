"""The unplug-timing probe (starter/probe.c) and its decoder (starter/probe.py) on the bench.

The bench cannot lose power, so these tests stop the SOFs (cable pulled, or a host
suspend), raise SUSP 3 ms later as the chip does, let the probe run for a while, then take
its RAM as it is at that moment, flip 2% of the bits as a short unplug did on the camera
(2026-12-10), and decode it.
"""
from __future__ import annotations

import random
import shutil
import subprocess
import sys

import pytest

import fx2bench as F
from pm import ROOT

sys.path.insert(0, str(ROOT / "starter"))
import probe as PR  # noqa: E402

STOCK = F.default_eeprom()


@pytest.fixture(scope="session")
def probe_ihx(tmp_path_factory):
    src = ROOT / "starter" / "probe.c"
    built = ROOT / "build" / "starter-probe.ihx"
    if built.exists() and built.stat().st_mtime >= src.stat().st_mtime:
        return built
    if not shutil.which("sdcc"):
        pytest.skip("sdcc not installed and build/starter-probe.ihx not built")
    d = tmp_path_factory.mktemp("probe")
    subprocess.run(["sdcc", "-mmcs51", "--model-small", "--std-sdcc99", "--opt-code-size",
                    "--iram-size", "0x100", "--code-loc", "0x0000", "--code-size", "0x0E00",
                    "--xram-loc", "0x0F00", "--xram-size", "0x100",
                    "-o", str(d / "starter-probe.ihx"), str(src)], check=True, capture_output=True)
    return d / "starter-probe.ihx"


def running(probe_ihx) -> F.Bench:
    """A stock camera with the probe released, as `starter_try.py probe` leaves it."""
    b = F.Bench(F.load_hex(probe_ihx), eeprom=STOCK)
    assert b.cpu_mhz == 12
    b.run_ms(200)                                 # clearing 12.8 KB takes it about 100 ms
    return b


def ram_after_unplug(b: F.Bench, seed=1, rate=0.0174) -> bytes:
    rnd = random.Random(seed)
    ram = bytearray(b.x[a] for a in range(0x4000))
    for i in range(len(ram)):
        for bit in range(8):
            if rnd.random() < rate:
                ram[i] ^= 1 << bit
    return bytes(ram)


def pull(b: F.Bench, power_ms: float, susp_after_ms: float = 3.0):
    """The cable comes out: SOFs stop; SUSP 3 ms later (if the power lasts); power_ms
    after the last SOF the CPU stops."""
    b.L.fx2_setv(b.m, 3, 0)                       # disconnected: no more SOFs
    if power_ms <= susp_after_ms:
        b.run_ms(power_ms)
        return
    b.run_ms(susp_after_ms)
    b.L.fx2_irq(b.m, 0xE65D, 0x08)                # SUSP
    b.run_ms(power_ms - susp_after_ms)


def test_leaves_usb_to_the_chip(probe_ihx):
    """It never touches USB: RENUM stays 0 and the chip's own device keeps answering."""
    b = running(probe_ihx)
    assert not b.renum and not b.x[0xE680] & 0x02
    dev = b.get_descriptor(1, 0, 18)
    assert dev.ok and dev.data[4:7] == b"\xff\xff\xff"
    st = PR.decode(bytes(b.x[a] for a in range(0x4000)))
    assert st["status_magic"] == "PRB1"
    assert st["sof_count_maybe"] > 400               # 8 per ms at high speed
    assert st["entries_written"] == 0 and st["tape_end_entry"] is None
    assert not st["susp_seen"]


@pytest.mark.parametrize("power_ms", [0.2, 1.0, 2.5, 12.0, 150.0, 2000.0])
def test_times_the_cpu_after_the_cable_is_pulled(probe_ihx, power_ms):
    b = running(probe_ihx)
    pull(b, power_ms)
    r = PR.decode(ram_after_unplug(b))
    assert r["header_ok"] and r["run"] == PR.RUN0
    if power_ms < 0.256:
        assert r["entries_written"] == 0 and r["tape_end_entry"] is None
        return
    tol = 0.05 * power_ms * 1000 + 300 if power_ms < 20 else 4096 + 512
    assert r["tape_end_us_after_last_sof"] == pytest.approx(power_ms * 1000, abs=tol)
    assert r["susp_seen"] == (power_ms > 3.0)
    if r["susp_seen"]:
        assert r["susp_us_after_last_sof"] == pytest.approx(3000, abs=200)


def test_a_suspend_and_resume_starts_a_new_run(probe_ihx):
    """A host suspend stops the SOFs too; when they come back the probe closes that tape,
    and a later cable pull is timed on a new run."""
    b = running(probe_ihx)
    b.L.fx2_setv(b.m, 10, 1)                      # suspended: no SOFs
    b.run_ms(3)
    b.L.fx2_irq(b.m, 0xE65D, 0x08)
    b.run_ms(20)
    b.L.fx2_setv(b.m, 10, 0)                      # resumed: the probe clears the tape
    b.run_ms(150)
    pull(b, 1.5)
    r = PR.decode(ram_after_unplug(b, seed=2))
    assert r["run"] == PR.RUN0 + 1 and r["runs_before"] == 1
    assert not r["susp_seen"]
    assert r["susp_of_an_earlier_run"]["run"] == PR.RUN0
    assert r["tape_end_us_after_last_sof"] == pytest.approx(1500, abs=200)
