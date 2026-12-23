#!/usr/bin/python3 -I
"""Install the next release once it has stayed published for a while.

  upgrade.py web|backend

Exit: 0 waiting or installed, 1 the install failed, 2 usage.
"""

import signal
import subprocess
import sys
from pathlib import Path

MODULES = Path(__file__).resolve().parent / "modules.py"
exec(compile(MODULES.read_bytes(), MODULES, "exec"), {"__file__": str(MODULES)})
import lib  # noqa: E402
from guards.release import SUMS_CAP, tag_for  # noqa: E402

WAIT = 24
HOLD = lib.ETC / "hold"
SEEN = lib.UPGRADE_DIR / "seen"
UNSENT = lib.UPGRADE_DIR / "unsent"


def published_sums(version: int, env: dict[str, str]) -> bytes | None:
    """Return the release's SHA256SUMS, or None when the fetch fails."""
    # root contacts the release host only once a file has waited
    nobody = ["setpriv", "--reuid=nobody", "--regid=nogroup", "--clear-groups"]
    curl = ["--no-new-privs", "curl", "--disable", "-fsSL", "-m", "120"]
    url = lib.release_url(version, "SHA256SUMS")
    command = [*nobody, *curl, "--max-filesize", str(SUMS_CAP), url]
    fetch = subprocess.run(command, stdout=subprocess.PIPE, env=env)
    return fetch.stdout if fetch.returncode == 0 else None


def send_unsent(role: str) -> None:
    """Post the kept alert, and delete it once it arrives."""
    if UNSENT.exists() and lib.post_from_root(role, lib.read(UNSENT)):
        UNSENT.unlink()


def main() -> int:
    role = sys.argv[1] if len(sys.argv) == 2 else ""
    if role not in ("web", "backend"):
        print(__doc__, file=sys.stderr, end="")
        return 2
    send_unsent(role)
    if HOLD.exists():
        return 0
    env = lib.request_env(role)
    version = int(lib.INSTALLED_VERSION) + 1
    # the web server goes first
    site = max((int(path.name) for path in lib.SITE_RELEASES.glob("*")), default=0)
    if role == "backend" and site < version:
        return 0
    sums = published_sums(version, env)
    if sums is None:
        return 0
    seen = f"{version} {lib.sha256(sums)}"
    last, _, checks = lib.read(SEEN).rpartition(" ")
    if last == seen and not checks.isdigit():
        return 0
    count = int(checks) + 1 if last == seen else 1
    SEEN.parent.mkdir(exist_ok=True)
    lib.write(SEEN, f"{seen} {count}")
    if count < WAIT:
        return 0
    tag = tag_for(version)
    text = f"ccs upgrade: {tag} failed to install, {role} role"
    text += "; see journalctl -u ccs-upgrade"
    # written first, so a killed run still alerts; a good install deletes it
    if count == WAIT:
        lib.write(UNSENT, text)
    # when systemd stops the unit, install.py goes back and this run still alerts
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    env["SUMS_SHA256"] = lib.sha256(sums)
    install = subprocess.run([lib.DEPLOY / "install.py", role, tag], env=env)
    if install.returncode == 0:
        return 0
    if install.returncode == lib.WENT_BACK:
        lib.write(SEEN, f"{seen} tried")
        lib.write(UNSENT, text)
    send_unsent(role)
    return 1


if __name__ == "__main__":
    lib.main(main)
