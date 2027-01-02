#!/usr/bin/python3 -I
"""Install one machine from a signed release, or upgrade it to a newer one.

  install.py backend site-vN [<web server address> <ccs-back folder> '<its host key>']
  install.py web site-vN [<backend IP address> '<push key>']

Exit: 0 installed, 1 refused or failed, 2 usage.
"""

import contextlib
import fcntl
import os
import shutil
import signal
import sys
import tempfile
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

MODULES = Path(__file__).resolve().parents[1] / "shared/modules.py"
exec(compile(MODULES.read_bytes(), MODULES, "exec"), {"__file__": str(MODULES)})
from checks.release import tag_for, unpack_release, version_of
from install import backend, machine, units, web
from shared import config, lib
from shared.alerts import post_from_root

LIB = Path("/usr/local/lib/ccs")
# in place only during a switch, so a boot finds it after a power cut
UNDO = units.FOLDER / "ccs-undo.service"
INSTALL_LOG = Path("/var/log/ccs-install.log")
LOCK = Path("/run/ccs-install.lock")
# each has GIVEN, how many arguments its first install takes, KEPT, the file that
# install leaves, and the steps check(), place(), configure() and start()
ROLES = {"backend": backend, "web": web}
# what an undo puts back as it was
SAVED = [machine.CONFIG, backend.KEPT, web.KEPT]
STOPS = (signal.SIGINT, signal.SIGTERM, signal.SIGQUIT)


def usage() -> NoReturn:
    print(__doc__, file=sys.stderr, end="")
    sys.exit(2)


def unpack(version: int, release: Path, old: Path | None) -> None:
    """Verify the archive beside deploy/, and move it into place.

    A release older than the one before the installed one is refused.
    """
    if old and version < int(old.name) - 1:
        raise lib.Stop(f"{tag_for(version)} is older than the installed release")
    (LIB / "releases").mkdir(parents=True, exist_ok=True)
    for killed in LIB.glob("tmp.*"):
        lib.remove(killed)
    # beside releases/, so the move is one rename and leaves no partial release
    folder = Path(tempfile.mkdtemp(prefix="tmp.", dir=LIB))
    try:
        tree = folder / "tree"
        copied = config.INSTALLED_DIR
        if not lib.accepts(
            unpack_release, copied, config.RELEASE_SIGNERS, version, tree
        ):
            raise lib.Stop(f"{tag_for(version)} doesn't verify")
        lib.rename_synced(tree, release)
    finally:
        lib.remove(folder)


def folder_tag(release: Path) -> str:
    """Return the tag of the release in a folder of LIB / "releases"."""
    return tag_for(int(release.name))


@dataclass
class Install:
    """The role, the release it moves to, the one it leaves, and the settings."""

    role: str
    new: Path
    old: Path | None
    unpacked: bool
    settings: dict[str, str]
    given: list[str]


def place(install: Install, release: Path) -> None:
    """Point current at the release, and install its files in place of any other's."""
    lib.swap(release, LIB / "current")
    units.install(release, install.role, (LIB / "releases").iterdir())
    ROLES[install.role].place(release, install.settings)


def arm_undo(role: str, old: Path) -> None:
    """Have a boot in the middle of the switch install the old release again."""
    script = f"{old}/deploy/install/install.py {role} {folder_tag(old)}"
    lib.write(
        UNDO,
        "[Unit]\nDescription=Go back a release, as a power cut stopped an install\n"
        "Wants=network-online.target\nAfter=network-online.target\n"
        f"[Service]\nType=oneshot\nExecStart={script}\n"
        "[Install]\nWantedBy=multi-user.target",
    )
    lib.run("systemctl", "enable", "--quiet", UNDO.name)
    lib.run("sync")


def disarm_undo() -> None:
    """Remove the unit once every file of the switch is on disk."""
    if UNDO.exists():
        lib.run("sync")
        lib.run("systemctl", "disable", "--quiet", UNDO.name)
        UNDO.unlink()


def switch(install: Install) -> None:
    """Place the new release, write the settings given, and start the role."""
    place(install, install.new)
    if install.given:
        ROLES[install.role].configure(install.settings, install.given)
    ROLES[install.role].start(install.new)


def undo(install: Install, old: Path, saved: Path) -> None:
    """Put back the saved files and the old release; delete a release this run made."""
    lib.log(f"Going back to release {old.name}.")
    for path in SAVED:
        if (saved / path.name).exists():
            shutil.copy2(saved / path.name, path)
        else:
            path.unlink(missing_ok=True)
    install.settings.update(machine.read_config())
    place(install, old)
    ROLES[install.role].start(old)
    if install.unpacked and install.new != old:
        lib.remove(install.new)
    lib.remove(saved)
    disarm_undo()
    lib.log(f"Back on release {old.name}, its units, settings and site.")


def log_failure(error: Exception) -> None:
    """Log why a step failed, as lib.main does."""
    if isinstance(error, lib.FAILED):
        lib.log_failed(error)
    else:
        traceback.print_exception(error)


def go_back(install: Install, saved: Path) -> None:
    """Undo the switch; when the undo stops, log how to end it."""
    if install.old is None:
        lib.remove(saved)
        return
    try:
        undo(install, install.old, saved)
    except Exception as error:
        log_failure(error)
        tag = folder_tag(install.old)
        lib.log(f"The undo stopped. To end it, install {tag} again.")


def announce(role: str, tag: str) -> None:
    """Post the install to the alert channel, so a wrong alert URL shows now."""
    if not lib.has_data(machine.ALERT_URL):
        print(f"{machine.ALERT_URL} is empty, so no alert reaches anyone yet.")
        return
    if post_from_root(role, f"ccs install: {tag}, {role} role"):
        print("The alert channel has the install.")
    else:
        print(
            "The install's alert didn't arrive;"
            " deploy/docs/ALERTS.md lists the usual causes."
        )


def finish(install: Install) -> None:
    """Keep the release before, to go back to by name, and say what was installed."""
    if install.old != install.new:
        lib.keep(f"{LIB}/releases/", install.new, install.old or "")
    announce(install.role, folder_tag(install.new))


def prepare(role: str, given: list[str]) -> dict[str, str]:
    """Check the keyring, the config and the machine, and install the role's packages.

    Return the settings: the config's, with the backend's given ones.
    """
    if not lib.has_data(config.RELEASE_SIGNERS):
        raise lib.Stop(
            f"put the release signers' keyring in {config.RELEASE_SIGNERS} first"
        )
    settings = machine.load_config()
    if not given and not ROLES[role].KEPT.exists():
        usage()
    try:
        ROLES[role].check(settings, given)
    except ValueError as malformed:
        print(malformed, file=sys.stderr)
        usage()
    machine.make_keyrings_readable()
    machine.install_packages(config.DEPLOY, role)
    machine.check_keys_only()
    return settings


def save_settings() -> Path:
    """Copy the config, the push key and the known host keys, for an undo."""
    saved = Path(tempfile.mkdtemp())
    for path in SAVED:
        if path.exists():
            shutil.copy2(path, saved)
    return saved


def write_to_log() -> tuple[int, int]:
    """Send all output to the log; return the old stdout and stderr."""
    # the commands write to the same file, so each line must go out at once
    lib.line_buffered()
    terminal = os.dup(1), os.dup(2)
    log = os.open(INSTALL_LOG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o666)
    os.dup2(log, 1)
    os.dup2(log, 2)
    os.close(log)
    return terminal


def show_log(stream: int) -> None:
    """Copy the log to the operator's stdout or stderr, unless the session dropped."""
    with contextlib.suppress(OSError), open(stream, "wb", closefd=False) as out:
        out.write(INSTALL_LOG.read_bytes())


def switch_over(install: Install) -> None:
    """Switch to the new release, and go back to the old one when a step fails.

    The output goes to the log, which the operator sees once it ends.
    """
    saved = save_settings()
    writes = f"the rest of the install writes to {INSTALL_LOG}"
    print(f"Switching to {folder_tag(install.new)}; {writes}.", flush=True)
    stdout, stderr = write_to_log()
    # half a switch is worse than a finished one, so no signal stops it or the undo
    for number in (signal.SIGHUP, *STOPS):
        signal.signal(number, signal.SIG_IGN)
    try:
        if install.old and not UNDO.exists():
            arm_undo(install.role, install.old)
        switch(install)
    except Exception as error:
        try:
            log_failure(error)
            go_back(install, saved)
        finally:
            show_log(stderr)
        sys.exit(1)
    try:
        lib.remove(saved)
        disarm_undo()
        finish(install)
    except Exception as error:
        log_failure(error)
        sys.exit(1)
    finally:
        show_log(stdout)


def main() -> None:
    # the services must read what this writes; the secrets are made root-only
    os.umask(0o022)
    # a stop before the switch ends the install at once: nothing needs an undo, and a
    # raise would kill a running apt-get
    for number in STOPS:
        signal.signal(number, signal.SIG_DFL)
    role, tag, *given = sys.argv[1:] if len(sys.argv) > 2 else ["", ""]
    version = version_of(tag)
    if role not in ROLES or version is None:
        usage()
    if len(given) not in (0, ROLES[role].GIVEN):
        usage()
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise lib.Stop(f"another install is running; its log is {INSTALL_LOG}")
    settings = prepare(role, given)

    # a release already on disk was checked when it arrived
    new = LIB / "releases" / str(version)
    current = LIB / "current"
    old = Path(os.readlink(current)) if current.is_symlink() else None
    unpacked = not new.is_dir()
    if unpacked:
        unpack(version, new, old)
    switch_over(Install(role, new, old, unpacked, settings, given))


if __name__ == "__main__":
    lib.main(main)
