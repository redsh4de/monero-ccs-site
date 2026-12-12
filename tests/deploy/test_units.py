"""The systemd units, as systemd itself reads them."""

import json
import shutil
from pathlib import Path

import pytest

from harness import DEPLOY, run

UNITS = sorted(DEPLOY.glob("*/ccs-*"))
SERVICES = [unit.name for unit in UNITS if unit.suffix == ".service"]
SYSTEM = Path("/etc/systemd/system")


@pytest.fixture(scope="module")
def installed():
    """Place the units, each service's sandbox and a release, as install.py does."""
    release = Path("/usr/local/lib/ccs/releases/1")
    shutil.copytree(DEPLOY, release / "deploy")
    Path("/usr/local/lib/ccs/current").symlink_to(release)
    Path("/etc/ccs").mkdir(exist_ok=True)
    shutil.copy(DEPLOY / "config.example", "/etc/ccs/config")
    for unit in UNITS:
        shutil.copy(unit, SYSTEM)
        if unit.suffix == ".service":
            dropins = SYSTEM / f"{unit.name}.d"
            dropins.mkdir()
            shutil.copy(DEPLOY / "sandbox.conf", dropins)
    return SYSTEM


def security(installed, service):
    """Return each setting the offline security review reports, and whether it is set."""
    command = ["systemd-analyze", "security", "--offline=yes", "--json=short", service]
    report = json.loads(run(*command, cwd=installed).stdout)
    return {entry["name"].removesuffix("="): entry for entry in report}


def test_the_units_load_cleanly(installed):
    checked = run(
        "systemd-analyze", "verify", "--man=no", *[u.name for u in UNITS], cwd=installed
    )
    assert checked.stdout + checked.stderr == ""


@pytest.mark.parametrize("service", SERVICES)
def test_each_service_runs_in_the_sandbox(installed, service):
    settings = security(installed, service)
    for name in ("NoNewPrivileges", "ProtectHome", "PrivateTmp"):
        assert settings[name]["set"], f"{service}: {name} is not set"
    assert "strict" in settings["ProtectSystem"]["description"]


@pytest.mark.parametrize(
    "service", ["ccs-update.service", "ccs-monitor.service", "ccs-values.service"]
)
def test_the_services_that_need_no_network_have_none(installed, service):
    assert security(installed, service)["PrivateNetwork"]["set"]


@pytest.mark.parametrize(
    "unit, setting",
    [
        ("ccs-monitor.service", "Wants=tor.service"),
        ("ccs-monitor.service", "After=tor.service"),
        ("ccs-monitor.service", "Type=oneshot"),
        ("ccs-monitor.service", "DynamicUser=yes"),
        ("ccs-monitor.service", "RuntimeDirectory=ccs-monitor"),
        ("ccs-monitor.service", "StateDirectory=ccs-monitor"),
        ("ccs-monitor.service", "UMask=0077"),
        ("ccs-monitor.service", "RuntimeDirectoryPreserve=yes"),
        (
            "ccs-monitor.service",
            "Environment=ALL_PROXY=socks5h://localhost/run/tor/socks",
        ),
        ("ccs-monitor.service", "LoadCredential=heartbeat_url:/etc/ccs/heartbeat_url"),
        ("ccs-monitor.service", "MemoryMax=1G"),
        ("ccs-monitor.service", "LimitFSIZE=300M"),
        ("ccs-monitor.service", "RestrictAddressFamilies=AF_UNIX"),
        ("ccs-monitor.service", "IPAddressDeny=any"),
        ("ccs-monitor.service", "TimeoutStartSec=1800"),
        ("ccs-monitor.service", "LoadCredential=alert_url:/etc/ccs/alert_url"),
        ("ccs-monitor.timer", "OnBootSec=10min"),
        ("ccs-monitor.timer", "OnUnitActiveSec=15min"),
        ("ccs-monitor.timer", "RandomizedDelaySec=10min"),
    ],
)
def test_the_monitor_keeps_its_bounds_credential_and_pace(installed, unit, setting):
    """ALERTS.md's holds count on the pace; the bounds hold a hostile site or render."""
    assert setting in (installed / unit).read_text().splitlines()
