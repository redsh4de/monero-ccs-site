"""The backend's part of an install: ccs-back's files, the push key and Tor."""

import os
import re
import stat
from pathlib import Path

from install import machine, units
from shared import config, lib

GIVEN = 3
KEPT = config.ETC / "known_hosts"


def unreadable(ccs_back: str) -> list[str]:
    """Return ccs-back's files and folders that other users cannot read or enter."""
    folder = Path(ccs_back).resolve()
    folders = [folder, *folder.parents]
    found = [str(path) for path in folders if not path.stat().st_mode & stat.S_IXOTH]
    for name in ["proposals.json", "complete.json", "proposals"]:
        path = f"{ccs_back}/{name}"
        try:
            mode = os.lstat(path).st_mode
        except OSError:
            continue
        if stat.S_ISREG(mode) and not mode & stat.S_IROTH:
            found.append(path)
        elif stat.S_ISDIR(mode) and (mode & 0o005) != 0o005:
            found.append(path)
    return found


def check(settings: dict[str, str], given: list[str]) -> None:
    """Put the arguments into the settings, and check both."""
    if given:
        settings["WEB_HOST"], settings["CCS_BACK"], host_key = given
        machine.check_key(host_key, "host key")
    patterns = {"WEB_HOST": r"[A-Za-z0-9.:-]+", "CCS_BACK": r"/[A-Za-z0-9._/-]+"}
    for name, pattern in patterns.items():
        value = settings.get(name, "")
        if not re.fullmatch(pattern, value):
            raise ValueError(f"{name} is missing or malformed: {value!r}")

    folder = Path(settings["CCS_BACK"]).resolve()
    if folder.is_relative_to("/home") or folder.is_relative_to("/root"):
        raise lib.Stop(
            "move ccs-back out of /home and /root, which the services cannot see"
        )
    if not os.path.isfile(f"{settings['CCS_BACK']}/complete.json"):
        raise lib.Stop(f"no {settings['CCS_BACK']}/complete.json: is ccs-back here?")
    # collect.py and the monitor read these as temporary users
    found = "\n".join(unreadable(settings["CCS_BACK"]))
    if found:
        raise lib.Stop(f"make ccs-back's files readable by all users: {found}")


def place(release: Path, settings: dict[str, str]) -> None:
    """Point the values path at ccs-back's JSON, and the monitor at its folder."""
    ccs_back = settings["CCS_BACK"]
    lib.run("install", "-d", units.FOLDER / "ccs-collect.path.d")
    # the empty PathChanged= clears the unit's own path
    lib.write(
        units.FOLDER / "ccs-collect.path.d/path.conf",
        f"[Path]\nPathChanged=\nPathChanged={ccs_back}/complete.json",
    )
    # the monitor renders what the web server sends: it must not see the wallet's files
    lib.write(
        units.FOLDER / "ccs-monitor.service.d/view.conf",
        "[Service]\n"
        "TemporaryFileSystem=/run:ro /var:ro /srv:ro /opt:ro\n"
        f"BindReadOnlyPaths=-/run/tor {ccs_back} /var/lib/ccs-backend\n"
        "BindReadOnlyPaths=-/run/reboot-required",
    )


def configure(settings: dict[str, str], given: list[str]) -> None:
    """Write the config, and the web server's host key, which the push checks."""
    rows = (f"{name}={value}\n" for name, value in settings.items())
    # whole or not at all, as an undo after a power cut reads it
    new = machine.CONFIG.with_name("config.new")
    new.touch(mode=0o600)
    new.write_text("".join(rows))
    new.replace(machine.CONFIG)
    lib.write(KEPT, f"web {given[-1]}")


def start(release: Path) -> None:
    """Make the keys and files on the first install, and start Tor and the units."""
    push_key, heartbeat_url = config.ETC / "push_key", config.ETC / "heartbeat_url"
    if not push_key.exists():
        keygen = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "ccs-push"]
        lib.run(*keygen, "-f", push_key)
    # the monitor's unit loads it, and does not start without it
    heartbeat_url.touch()
    push_key.chmod(0o600)
    heartbeat_url.chmod(0o600)
    lib.run("systemctl", "enable", "--now", "--quiet", "tor")
    units.enable(release, "backend")
