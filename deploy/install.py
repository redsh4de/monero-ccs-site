#!/usr/bin/python3 -I
"""Install one machine from a signed release, or upgrade it to a newer one.

  install.py backend site-vN [<web server address> <ccs-back folder>]
  install.py web site-vN [<backend IP address> '<push key>']

Exit: 0 installed, 1 refused or failed, 2 usage, 3 the switch failed and went back.
"""

import contextlib
import fcntl
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

MODULES = Path(__file__).resolve().parent / "modules.py"
exec(compile(MODULES.read_bytes(), MODULES, "exec"), {"__file__": str(MODULES)})
import lib  # noqa: E402
from guards.release import tag_for, unpack_release, version_of  # noqa: E402
from guards.values import VALUES_CAP  # noqa: E402

LIB = Path("/usr/local/lib/ccs")
UNITS = Path("/etc/systemd/system")
CONFIG = lib.ETC / "config"
ALERT_URL = lib.ETC / "alert_url"
KNOWN_HOSTS = lib.ETC / "known_hosts"
AUTHORIZED_KEYS = Path("/home/ccs-fetch/.ssh/authorized_keys")
CERT = Path("/etc/ssl/ccs/fullchain.pem")
INSTALL_LOG = Path("/var/log/ccs-install.log")
LOCK = Path("/run/ccs-install.lock")
TMPFILES = "/etc/tmpfiles.d/ccs-web.conf"
# what an undo puts back as it was
SAVED = [CONFIG, AUTHORIZED_KEYS, KNOWN_HOSTS]
ADDRESS_FILES = [lib.ADDRESS_SIGNERS, lib.ADDRESS_LIST, Path(f"{lib.ADDRESS_LIST}.asc")]
# sh runs it on each push; the \" are quotes inside the command="..." option. Its folder
# stays tmpfiles.conf's /var/lib/ccs/in, whatever CCS_DIR install.py runs with.
PUSH_COMMAND = (
    f"f=$(mktemp /var/lib/ccs/in/{lib.PUSH_TEMPLATE})"
    # one byte past the cap, so guards/values.py refuses a bigger push
    rf" && head -c {VALUES_CAP + 1} > \"$f\""
    r" && chmod 644 \"$f\""
    r" && mv \"$f\" /var/lib/ccs/in/values"
)
STOPS = (signal.SIGINT, signal.SIGTERM, signal.SIGQUIT)


def usage() -> NoReturn:
    print(__doc__, file=sys.stderr, end="")
    sys.exit(2)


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
    lib.run("install", "-d", lib.ETC)
    if not CONFIG.exists():
        lib.run("install", "-m", "0600", lib.DEPLOY / "config.example", CONFIG)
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
    if not shutil.which("sshd"):
        return
    # sshd -T reads the files, not the running sshd, and skips most Match blocks
    settings = subprocess.run(["sshd", "-T"], stdout=subprocess.PIPE, text=True)
    if settings.returncode != 0 or takes_passwords(settings.stdout):
        raise lib.Stop(
            "sshd may take passwords: turn PasswordAuthentication and"
            " KbdInteractiveAuthentication off in /etc/ssh/sshd_config.d/,"
            " reload ssh, then run this again"
        )


def check_tls_key() -> None:
    """Stop when other users can read the TLS key, or the file its link points at."""
    key = CERT.with_name("privkey.pem")
    if not key.exists():
        return
    key = key.resolve()
    if key.stat().st_mode & stat.S_IROTH:
        raise lib.Stop(f"make {key} readable by root only: chmod 600 {key}")


def unreadable(ccs_back: str) -> list[str]:
    """Return ccs-back's files and folders that other users cannot read."""
    found = []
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


def check_backend_config(settings: dict[str, str]) -> None:
    """Check the two settings, given or from the config."""
    patterns = {"WEB_HOST": r"[A-Za-z0-9.:-]+", "CCS_BACK": r"/[A-Za-z0-9._/-]+"}
    for name, pattern in patterns.items():
        value = settings.get(name, "")
        if not re.fullmatch(pattern, value):
            print(f"{name} is missing or malformed: {value!r}", file=sys.stderr)
            usage()

    # the public name can point at the old site, and ssh would trust its key
    public = settings.get("SITE", lib.SITE).split("://", 1)[-1].split("/", 1)[0]
    if settings["WEB_HOST"].lower().rstrip(".") == public.lower().rstrip("."):
        raise lib.Stop(
            "set WEB_HOST to the web server's own address, not the public name"
        )
    if not os.path.isdir(settings["CCS_BACK"]):
        raise lib.Stop(f"no folder {settings['CCS_BACK']}: is this the backend?")
    # values.py and the monitor read these as temporary users
    found = "\n".join(unreadable(settings["CCS_BACK"]))
    if found:
        raise lib.Stop(f"make ccs-back's files readable by all users: {found}")


def check_push_key_args(backend_ip: str, push_key: str) -> None:
    """Check the two values of the push key's line."""
    # sshd matches from= to a host name only with UseDNS on
    if not re.fullmatch(r"[0-9A-Fa-f.:]+", backend_ip):
        usage()
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+=*( [A-Za-z0-9@._-]+)?", push_key):
        raise lib.Stop("the push key must be the backend's /etc/ccs/push_key.pub")


def make_keyrings_readable() -> None:
    """Make the keyrings and the address list readable by the services' users."""
    for path in [lib.RELEASE_SIGNERS, *ADDRESS_FILES]:
        if path.exists():
            path.chmod(0o644)


def install_packages(deploy: Path, role: str) -> None:
    """Install what a release lists for the role, but not what that only recommends."""
    lists = [deploy / "packages", deploy / role / "packages"]
    rows = [row for path in lists for row in path.read_text().splitlines()]
    packages = [row for row in rows if not row.startswith("#")]
    options = ["-y", "-qq", "--no-upgrade", "--no-install-recommends"]
    install = ["apt-get", "install", *options, *packages]
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    if not lib.succeeds(*install, stdout=subprocess.DEVNULL, env=env):
        # nothing else may have updated apt's lists since the setup
        lib.run("apt-get", "update", "-qq", env=env)
        lib.run(*install, stdout=subprocess.DEVNULL, env=env)


def download_release(
    role: str, version: int, release: Path, old: Path | None, host: str
) -> None:
    """Download the release, verify it, install its packages, and move it into place.

    A release older than the one installed is refused, and so is one whose SHA256SUMS
    isn't the file that upgrade.py waited for.
    """
    if old and version < int(old.name):
        raise lib.Stop(f"{tag_for(version)} is older than the installed release")
    (LIB / "releases").mkdir(parents=True, exist_ok=True)
    for killed in LIB.glob("tmp.*"):
        lib.remove(killed)
    # beside releases/, so the move is one rename and leaves no partial release
    download = Path(tempfile.mkdtemp(prefix="tmp.", dir=LIB))
    try:
        lib.get_release(version, download, host)
        tree = download / "tree"
        if not lib.accepts(
            unpack_release, download, lib.RELEASE_SIGNERS, version, tree
        ):
            raise lib.Stop(f"{tag_for(version)} doesn't verify")
        waited = os.environ.get("SUMS_SHA256")
        if waited and waited != lib.sha256((download / "SHA256SUMS").read_bytes()):
            raise lib.Stop(f"{tag_for(version)} isn't the one upgrade.py waited for")
        install_packages(tree / "deploy", role)
        lib.rename_synced(tree, release)
    finally:
        lib.remove(download)


def unit_files(release: Path, role: str, *kinds: str) -> list[Path]:
    """Return the release's units of those kinds for the role."""
    folders = [release / "deploy" / role, release / "deploy"]
    found = [folder.glob(f"*.{kind}") for folder in folders for kind in kinds]
    return [unit for units in found for unit in sorted(units)]


def install_web_files(source: Path) -> None:
    """Install the web server's users, folders, nginx site and nginx sandbox."""
    sysusers = "/etc/sysusers.d/ccs-web.conf"
    lib.run("install", "-D", "-m", "0644", source / "tmpfiles.conf", TMPFILES)
    lib.run("install", "-D", "-m", "0644", source / "sysusers.conf", sysusers)
    site = "/etc/nginx/sites-enabled/ccs.conf"
    lib.run("install", "-m", "0644", source / "nginx.conf", site)
    Path("/etc/nginx/sites-enabled/default").unlink(missing_ok=True)
    sandbox = UNITS / "nginx.service.d/ccs-sandbox.conf"
    lib.run("install", "-D", "-m", "0644", source / "nginx-sandbox.conf", sandbox)


def install_files(release: Path, role: str, other: Path | None) -> None:
    """Install the role's units and files; remove each unit only the other has."""
    source = release / "deploy" / role
    kinds = ["service", "path", "timer"]
    units = unit_files(release, role, *kinds)
    names = [unit.name for unit in units]
    for unit in unit_files(other, role, *kinds) if other else []:
        if (UNITS / unit.name).exists() and unit.name not in names:
            lib.run("systemctl", "disable", "--now", "--", unit.name)
            lib.remove(UNITS / unit.name)
            lib.remove(UNITS / f"{unit.name}.d")
    lib.run("install", "-m", "0644", *units, UNITS)
    lib.run("install", "-d", UNITS / "ccs-upgrade.service.d")
    lib.write(
        UNITS / "ccs-upgrade.service.d/role.conf", f"[Service]\nEnvironment=ROLE={role}"
    )
    for service in sorted(source.glob("*.service")):
        sandbox = UNITS / f"{service.name}.d/sandbox.conf"
        lib.run("install", "-D", "-m", "0644", release / "deploy/sandbox.conf", sandbox)
    if role == "web":
        install_web_files(source)


def write_backend_units(ccs_back: str) -> None:
    """Point the values path at ccs-back's JSON, and the monitor at its folder."""
    lib.run("install", "-d", UNITS / "ccs-values.path.d")
    # the empty PathChanged= clears the unit's own path
    lib.write(
        UNITS / "ccs-values.path.d/path.conf",
        f"[Path]\nPathChanged=\nPathChanged={ccs_back}/proposals.json",
    )
    # the monitor renders what the web server sends: it must not see the wallet's files
    lib.write(
        UNITS / "ccs-monitor.service.d/view.conf",
        "[Service]\n"
        "TemporaryFileSystem=/var:ro /srv:ro /opt:ro\n"
        f"BindReadOnlyPaths={ccs_back} /var/lib/ccs-backend",
    )


def enable_units(release: Path, role: str) -> None:
    """Start the release's paths and timers, now and at each boot."""
    units = [unit.name for unit in unit_files(release, role, "path", "timer")]
    lib.run("systemctl", "daemon-reload")
    lib.run("systemctl", "enable", "--now", "--quiet", *units)


def start_backend(release: Path, settings: dict[str, str]) -> None:
    """Make the backend's keys and files on the first install; start its units."""
    push_key, heartbeat_url = lib.ETC / "push_key", lib.ETC / "heartbeat_url"
    if not push_key.exists():
        keygen = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "ccs-push"]
        lib.run(*keygen, "-f", push_key)
    # the monitor's unit loads it, and does not start without it
    heartbeat_url.touch()
    push_key.chmod(0o600)
    heartbeat_url.chmod(0o600)
    web_host = settings["WEB_HOST"]
    found = ["ssh-keygen", "-F", web_host, "-f", KNOWN_HOSTS]
    if not lib.succeeds(*found, capture_output=True):
        with open(KNOWN_HOSTS, "w") as file:
            lib.run("ssh-keyscan", "-q", "-t", "ed25519", web_host, stdout=file)
        if not lib.has_data(KNOWN_HOSTS):
            raise lib.Stop(f"can't read {web_host}'s host key")
        print(
            "The web server's host key; check it matches"
            " ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub there:"
        )
        lib.run("ssh-keygen", "-lf", KNOWN_HOSTS)

    write_backend_units(settings["CCS_BACK"])
    lib.run("systemctl", "enable", "--now", "--quiet", "tor")
    enable_units(release, "backend")


def write_push_key(backend_ip: str, push_key: str) -> None:
    """Let the key, from that address only, replace in/values and nothing else."""
    line = f'restrict,from="{backend_ip}",command="{PUSH_COMMAND}" {push_key}'
    lib.write(AUTHORIZED_KEYS, line)


def write_backend_config(settings: dict[str, str]) -> None:
    """Write WEB_HOST and CCS_BACK into the config lines that set them."""
    text = CONFIG.read_text()
    for name in ["WEB_HOST", "CCS_BACK"]:
        line = f"{name}={settings[name]}"
        text, found = re.subn(f"^{name}=.*", lambda _: line, text, flags=re.M)
        if not found:
            text += f"\n{line}\n"
    CONFIG.write_text(text)


def renders() -> bool:
    """Render with the current release; with a certificate, have nginx check it."""
    # twice, as systemd joins a start to a run already going
    for _ in range(2):
        if not lib.succeeds("systemctl", "start", "ccs-update.service"):
            return False
    return not CERT.exists() or lib.succeeds("nginx", "-t")


def start_web(release: Path) -> None:
    """Start the units, and stop unless the new release renders."""
    enable_units(release, "web")
    if not renders():
        tag = folder_tag(release)
        raise lib.Stop(f"{tag} failed to render, or nginx refused its site")
    if CERT.exists():
        lib.run("systemctl", "restart", "nginx")
        # an nginx from before its sandbox deletes the pid file link as it stops
        lib.run("systemd-tmpfiles", "--create", TMPFILES)
    else:
        print(
            "Put the certificate in /etc/ssl/ccs/ (fullchain.pem,"
            " privkey.pem), then run setup.sh again."
        )


def place(role: str, release: Path, other: Path | None) -> None:
    """Point current at the release, and install its files in place of the other's."""
    lib.swap(release, LIB / "current")
    install_files(release, role, other)
    if role == "web":
        lib.run("systemd-sysusers")
        lib.run("systemd-tmpfiles", "--create", TMPFILES)


def folder_tag(release: Path) -> str:
    """Return the tag of the release in a folder of LIB / "releases"."""
    return tag_for(int(release.name))


def start_role(role: str, release: Path, settings: dict[str, str]) -> None:
    """Start the role on the release in current."""
    if role == "backend":
        start_backend(release, settings)
    else:
        start_web(release)


@dataclass
class Install:
    """The role, the release it moves to, the one it leaves, and the settings."""

    role: str
    new: Path
    old: Path | None
    downloaded: bool
    settings: dict[str, str]
    given: list[str]


def switch(install: Install) -> None:
    """Place the new release, write the settings given, and start the role."""
    place(install.role, install.new, install.old)
    if any(install.given):
        if install.role == "backend":
            write_backend_config(install.settings)
        else:
            write_push_key(*install.given)
    start_role(install.role, install.new, install.settings)


def undo(install: Install, old: Path, saved: Path) -> None:
    """Put back the saved files and the old release; delete a release this run made."""
    lib.log(f"Going back to release {old.name}.")
    for path in SAVED:
        if (saved / path.name).exists():
            shutil.copy2(saved / path.name, path)
        else:
            path.unlink(missing_ok=True)
    install.settings.update(read_config())
    place(install.role, old, install.new)
    start_role(install.role, old, install.settings)
    if install.downloaded and install.new != old:
        lib.remove(install.new)
    lib.remove(saved)
    lib.log(f"Back on release {old.name}, its units, settings and site.")


def log_failure(error: BaseException) -> None:
    """Log why a step failed, as lib.main does; a stop signal's exit says nothing."""
    if isinstance(error, lib.FAILED):
        lib.log_failed(error)
    elif not isinstance(error, SystemExit):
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
    if not lib.has_data(ALERT_URL):
        print(f"{ALERT_URL} is empty, so no alert reaches anyone yet.")
        return
    if lib.post_from_root(role, f"ccs install: {tag}, {role} role"):
        print("The alert channel has the install.")
    else:
        print(
            "The install's alert didn't arrive;"
            " deploy/docs/ALERTS.md lists the usual causes."
        )


def print_files_to_place() -> None:
    for path in ADDRESS_FILES:
        if not path.exists():
            print(f"Still to place by hand: {path}")


def finish(install: Install) -> None:
    """Keep the release before, to go back to by name, and say what was installed."""
    if install.old != install.new:
        lib.keep(f"{LIB}/releases/", install.new, install.old or "")
        # so a release that the machine goes back from waits its full time again
        lib.remove(lib.UPGRADE_DIR)
    tag = folder_tag(install.new)
    announce(install.role, tag)
    print_files_to_place()


def prepare_machine(role: str, args: list[str]) -> dict[str, str]:
    """Check the keyring, the config and the machine, and install the role's packages.

    Return the settings: the config's, with the backend's given ones.
    """
    if not lib.has_data(lib.RELEASE_SIGNERS):
        raise lib.Stop(
            f"put the release signers' keyring in {lib.RELEASE_SIGNERS} first"
        )
    settings = load_config()
    if role == "backend":
        if any(args):
            settings.update(WEB_HOST=args[0], CCS_BACK=args[1])
        check_backend_config(settings)
    else:
        if any(args) or not AUTHORIZED_KEYS.exists():
            check_push_key_args(*args)
        check_tls_key()
    make_keyrings_readable()
    install_packages(lib.DEPLOY, role)
    check_keys_only()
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


def ignore_stops() -> None:
    """Ignore INT, TERM and QUIT, here and in each command run from now on."""
    for number in STOPS:
        signal.signal(number, signal.SIG_IGN)


def on_stop(number: int, frame: object) -> None:
    """End the install as a failed step does, and ignore any later stop."""
    ignore_stops()
    sys.exit(1)


def switch_over(install: Install) -> None:
    """Switch to the new release, and go back to the old one when anything stops it.

    The output goes to the log, which the operator sees once it ends.
    """
    saved = save_settings()
    writes = f"the rest of the install writes to {INSTALL_LOG}"
    print(f"Switching to {folder_tag(install.new)}; {writes}.", flush=True)
    stdout, stderr = write_to_log()
    try:
        # a hangup stops neither the switch nor the undo
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        for number in STOPS:
            signal.signal(number, on_stop)
        switch(install)
    except BaseException as error:
        ignore_stops()
        try:
            log_failure(error)
            go_back(install, saved)
        finally:
            show_log(stderr)
        sys.exit(lib.WENT_BACK)
    try:
        lib.remove(saved)
        finish(install)
    except BaseException as error:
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
    role, tag, *args = (sys.argv[1:] + ["", "", "", ""])[:4]
    version = version_of(tag)
    if role not in ["backend", "web"] or version is None or len(sys.argv) > 5:
        usage()
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise lib.Stop(f"another install is running; its log is {INSTALL_LOG}")
    settings = prepare_machine(role, args)

    # a release already on disk was checked when it arrived
    new = LIB / "releases" / str(version)
    current = LIB / "current"
    old = Path(os.readlink(current)) if current.is_symlink() else None
    downloaded = not new.is_dir()
    if downloaded:
        host = settings.get("RELEASES", lib.RELEASES)
        download_release(role, version, new, old, host)
    switch_over(Install(role, new, old, downloaded, settings, args))


if __name__ == "__main__":
    lib.main(main)
