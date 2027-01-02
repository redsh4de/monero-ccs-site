"""Install a release's systemd units, each service in the sandbox."""

from collections.abc import Iterable
from pathlib import Path

from shared import lib

FOLDER = Path("/etc/systemd/system")


def files(release: Path, role: str, *kinds: str) -> list[Path]:
    """Return the release's units of those kinds for the role."""
    folder = release / "deploy" / role
    return [unit for kind in kinds for unit in sorted(folder.glob(f"*.{kind}"))]


def install(release: Path, role: str, others: Iterable[Path]) -> None:
    """Install the role's units, and remove each unit that only other releases have."""
    kinds = ["service", "path", "timer"]
    units = files(release, role, *kinds)
    names = [unit.name for unit in units]
    for unit in (unit for other in others for unit in files(other, role, *kinds)):
        if (FOLDER / unit.name).exists() and unit.name not in names:
            lib.run("systemctl", "disable", "--now", "--", unit.name)
            lib.remove(FOLDER / unit.name)
            lib.remove(FOLDER / f"{unit.name}.d")
    lib.run("install", "-m", "0644", *units, FOLDER)
    sandbox = release / "deploy/install/sandbox.conf"
    for unit in files(release, role, "service"):
        dropin = FOLDER / f"{unit.name}.d/sandbox.conf"
        lib.run("install", "-D", "-m", "0644", sandbox, dropin)


def enable(release: Path, role: str) -> None:
    """Start the role's paths and timers, now and at each boot."""
    names = [unit.name for unit in files(release, role, "path", "timer")]
    lib.run("systemctl", "daemon-reload")
    lib.run("systemctl", "enable", "--now", "--quiet", *names)
