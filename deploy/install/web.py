"""The web server's part of an install: the push key, the users and nginx."""

import re
import stat
from pathlib import Path

from checks.release import tag_for
from checks.values import VALUES_CAP
from install import machine, units
from shared import lib

GIVEN = 2
KEPT = Path("/home/ccs-fetch/.ssh/authorized_keys")
CERT = Path("/etc/ssl/ccs/fullchain.pem")
TMPFILES = "/etc/tmpfiles.d/ccs-web.conf"
# sh runs it on each push. Its folder stays tmpfiles.conf's /var/lib/ccs/in, whatever
# CCS_DIR install.py runs with.
PUSH_COMMAND = (
    # rm, so a push that hung keeps its own file
    "cd /var/lib/ccs/in && rm -f values.new"
    # one byte past the cap, so checks/values.py refuses a bigger push
    f" && head -c {VALUES_CAP + 1} >values.new"
    " && chmod 644 values.new && mv values.new values"
    # the backend keeps a copy of the pins; there are none before the first render
    " && { cat ../state/values || true; }"
)


def check_tls_key() -> None:
    """Stop when other users can read the TLS key, or the file its link points at."""
    key = CERT.with_name("privkey.pem")
    if not key.exists():
        return
    key = key.resolve()
    if key.stat().st_mode & stat.S_IROTH:
        raise lib.Stop(f"make {key} readable by root only: chmod 600 {key}")


def check(settings: dict[str, str], given: list[str]) -> None:
    """Check the backend's address, its push key and the TLS key."""
    if given:
        address, push_key = given
        # sshd matches from= to a host name only with UseDNS on
        if not re.fullmatch(r"[0-9A-Fa-f.:]+", address):
            raise ValueError(f"not an IP address: {address!r}")
        machine.check_key(push_key, "push key")
    check_tls_key()


def place(release: Path, settings: dict[str, str]) -> None:
    """Install the release's users, folders, nginx site and nginx sandbox."""
    copies = {
        "tmpfiles.conf": TMPFILES,
        "sysusers.conf": "/etc/sysusers.d/ccs-web.conf",
        "nginx.conf": "/etc/nginx/sites-enabled/ccs.conf",
        "nginx-sandbox.conf": units.FOLDER / "nginx.service.d/ccs-sandbox.conf",
    }
    for name, path in copies.items():
        lib.run("install", "-D", "-m", "0644", release / "deploy/web" / name, path)
    Path("/etc/nginx/sites-enabled/default").unlink(missing_ok=True)
    lib.run("systemd-sysusers")
    # sysusers locks the account, and sshd without PAM then refuses its key
    lib.run("usermod", "-p", "*", "ccs-fetch")
    lib.run("systemd-tmpfiles", "--create", TMPFILES)


def configure(settings: dict[str, str], given: list[str]) -> None:
    """Let the push key, from the backend only, replace in/values and nothing else."""
    address, push_key = given
    line = f'restrict,from="{address}",command="{PUSH_COMMAND}" {push_key}'
    lib.write(KEPT, line)


def renders() -> bool:
    """Render with the current release; with a certificate, have nginx check it."""
    # not start, which would join a run of the other release
    rendered = lib.succeeds("systemctl", "restart", "ccs-publish.service")
    return rendered and (not CERT.exists() or lib.succeeds("nginx", "-t"))


def start(release: Path) -> None:
    """Start the units, and stop unless the new release renders."""
    units.enable(release, "web")
    if not renders():
        tag = tag_for(int(release.name))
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
