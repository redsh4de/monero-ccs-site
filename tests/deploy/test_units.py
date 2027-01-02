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
    Path("/etc/ccs/config").touch()
    for unit in UNITS:
        shutil.copy(unit, SYSTEM)
    for service in SERVICES:
        dropins = SYSTEM / f"{service}.d"
        dropins.mkdir()
        shutil.copy(DEPLOY / "install/sandbox.conf", dropins)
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
    "service", ["ccs-publish.service", "ccs-monitor.service", "ccs-collect.service"]
)
def test_the_services_that_need_no_network_have_none(installed, service):
    assert security(installed, service)["PrivateNetwork"]["set"]


def test_the_web_server_looks_for_old_amounts_each_hour(installed):
    """No push starts it while the backend is down."""
    lines = (installed / "ccs-fetch.timer").read_text().splitlines()
    assert {"OnCalendar=hourly", "RandomizedDelaySec=5min"} <= set(lines)


def test_the_monitor_keeps_its_bounds_credential_and_pace(installed):
    """ALERTS.md's holds count on the pace; the bounds hold a hostile site or render."""
    settings = """Wants=tor.service After=tor.service Type=oneshot DynamicUser=yes
        RuntimeDirectory=ccs-monitor RuntimeDirectoryPreserve=yes UMask=0077
        StateDirectory=ccs-monitor MemoryMax=1G LimitFSIZE=10M TimeoutStartSec=1800
        Environment=ALL_PROXY=socks5h://localhost/run/tor/socks IPAddressDeny=any
        RestrictAddressFamilies=AF_UNIX LoadCredential=alert_url:/etc/ccs/alert_url
        LoadCredential=heartbeat_url:/etc/ccs/heartbeat_url OnBootSec=10min
        OnUnitActiveSec=15min RandomizedDelaySec=10min""".split()
    units = [installed / "ccs-monitor.service", installed / "ccs-monitor.timer"]
    lines = {line for unit in units for line in unit.read_text().splitlines()}
    assert set(settings) - lines == set()
    fetch = (installed / "ccs-fetch.service").read_text().splitlines()
    assert "LoadCredential=alert_url:/etc/ccs/alert_url" in fetch
