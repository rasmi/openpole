"""pytest configuration for the PoleMaster firmware conformance suite.

Run it against a firmware image:

    pytest tests --firmware build/openpole.hex

--profile selects whose behavior is expected. "openpole" (the default) is the
behavior the spec asks of our firmware. The two QHY profiles exist so the
suite itself can be validated against QHY's original builds: tests marked
``deviates(profile, ...)`` are expected to fail there (strict xfail), and
tests marked ``requires(feature)`` are skipped where the build lacks the
feature.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pm import PROFILES, PoleMaster   # noqa: E402


def pytest_addoption(parser):
    g = parser.getgroup("polemaster")
    g.addoption("--firmware", action="store", default=None,
                help="Intel HEX firmware image to test")
    g.addoption("--profile", action="store", default="openpole", choices=sorted(PROFILES),
                help="expected behavior (default: openpole)")
    g.addoption("--usb-id", action="store", default=None,
                help="VID:PID the openpole build reports (default: the pid.codes test ID)")


def pytest_configure(config):
    config.addinivalue_line("markers", "requires(feature): skip unless the profile has the feature")
    config.addinivalue_line("markers", "deviates(profile, reason): this profile is known to differ (strict xfail)")
    config.addinivalue_line("markers", "slow: long emulated run (seconds of firmware time)")


def pytest_collection_modifyitems(config, items):
    prof = PROFILES[config.getoption("--profile")]
    for item in items:
        for m in item.iter_markers("requires"):
            for feat in m.args:
                if feat not in prof.features:
                    item.add_marker(pytest.mark.skip(reason=f"{prof.name} has no '{feat}'"))
        for m in item.iter_markers("deviates"):
            if prof.name in (m.args[0] if isinstance(m.args[0], (list, tuple)) else [m.args[0]]):
                item.add_marker(pytest.mark.xfail(strict=True, reason=m.args[1] if len(m.args) > 1 else ""))


@pytest.fixture(scope="session")
def profile(pytestconfig):
    p = PROFILES[pytestconfig.getoption("--profile")]
    usb_id = pytestconfig.getoption("--usb-id")
    if usb_id:
        vid, pid = (int(v, 16) for v in usb_id.split(":"))
        p = p.with_usb_id(vid, pid)
    return p


@pytest.fixture(scope="session")
def firmware(pytestconfig):
    fw = pytestconfig.getoption("--firmware")
    if not fw:
        pytest.exit("pass --firmware path/to/image.hex", returncode=4)
    if not Path(fw).exists():
        pytest.exit(f"firmware image not found: {fw}", returncode=4)
    return fw


def _make(firmware, profile, request, **kw):
    pm = PoleMaster(firmware, profile, **kw)
    request.addfinalizer(pm.close)
    return pm


@pytest.fixture
def device(firmware, profile, request):
    """A freshly powered, enumerated camera (high speed). Nothing sent yet."""
    pm = _make(firmware, profile, request)
    pm.power_on()
    return pm


@pytest.fixture
def make_device(firmware, profile, request):
    """Factory for cameras with custom EEPROM contents, sensor values or bus speed."""
    def make(**kw):
        return _make(firmware, profile, request, **kw)
    return make


@pytest.fixture
def live(device):
    """A camera after the Android app's connect sequence: D1 A0 0 (0, 1, 1), then A6 00."""
    device.connect_like_app()
    return device
