"""Prepare a machine for either role: its config, its keyrings, its packages and sshd."""

import os
import re
import subprocess
from pathlib import Path

from shared import config, lib

CONFIG = config.ETC / "config"
ALERT_URL = config.ETC / "alert_url"


def read_config() -> dict[str, str]:
    """Return the config's KEY=value lines as a mapping.

    A quote or a space would mean one thing here and another to systemd.
    """
    lines = CONFIG.read_text().split("\n")
    settings = [line for line in lines if line and not line.startswith("#")]
    for line in settings:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=[^\s'\"\\]*", line):
            raise lib.Stop(
                f"write {CONFIG} as KEY=value lines, with no quotes: {line!r}"
            )
    return dict(line.split("=", 1) for line in settings)


def load_config() -> dict[str, str]:
    """Make the config and alert URL files on the first install; return the config."""
    lib.run("install", "-d", config.ETC)
    CONFIG.touch()
    ALERT_URL.touch()
    CONFIG.chmod(0o600)
    ALERT_URL.chmod(0o600)
    return read_config()


def takes_passwords(settings: str) -> bool:
    """Return whether the settings that sshd -T prints let a password alone log in."""
    found = dict(line.partition(" ")[::2] for line in settings.splitlines())
    password = found.get("passwordauthentication") != "no"
    kbd = found.get("kbdinteractiveauthentication") != "no"
    methods = found.get("authenticationmethods")
    keyed = methods is not None and all(
        re.search(r"(^|,)publickey(,|$)", method) for method in methods.split()
    )
    return (password or kbd) and not keyed


def check_keys_only() -> None:
    """Stop while sshd's global settings let a password alone log in."""
    # sshd -T reads the files, not the running sshd, and skips most Match blocks
    settings = subprocess.run(["sshd", "-T"], stdout=subprocess.PIPE, text=True)
    if settings.returncode != 0 or takes_passwords(settings.stdout):
        raise lib.Stop(
            "sshd may take passwords: turn PasswordAuthentication and"
            " KbdInteractiveAuthentication off in /etc/ssh/sshd_config.d/,"
            " reload ssh, then run this again"
        )


def check_key(key: str, name: str) -> None:
    """Stop unless the key is one line of an ed25519 public key file."""
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+=*( [A-Za-z0-9@._-]+)?", key):
        raise lib.Stop(f"the {name} must be one line of an ed25519 public key file")


def make_keyrings_readable() -> None:
    """Make the keyrings and the address list readable by the services' users."""
    signed = [config.ADDRESS_LIST, Path(f"{config.ADDRESS_LIST}.asc")]
    for path in [config.RELEASE_SIGNERS, config.ADDRESS_SIGNERS, *signed]:
        if path.exists():
            path.chmod(0o644)


def install_packages(deploy: Path, role: str) -> None:
    """Install the packages a release lists for the role, and none they recommend."""
    lists = [deploy / "install/packages", deploy / role / "packages"]
    rows = [row for path in lists for row in path.read_text().splitlines()]
    packages = [word for row in rows for word in row.partition("#")[0].split()]
    # install waits while the daily security fixes hold dpkg's lock
    apt = ["apt-get", "-qq", "-o", "DPkg::Lock::Timeout=300"]
    options = ["-y", "--no-upgrade", "--no-install-recommends"]
    install = [*apt, "install", *options, *packages]
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    lib.run(*install, stdout=subprocess.DEVNULL, env=env)
