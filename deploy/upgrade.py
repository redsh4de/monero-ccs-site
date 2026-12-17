#!/usr/bin/python3 -I
"""Install the next release once it has stayed published for a while.

  upgrade.py web|backend

ccs-upgrade.timer runs it hourly, with the role install.py gave it. It fetches the next
release's SHA256SUMS as nobody, so no reply reaches root before install.py checks the
signatures. install.py runs once WAIT checks have found the same file, and each hour
after a failure, unless its switch failed and went back. It alerts on the first
failure, and on a switch that went back. An alert that cannot be posted is tried again
each hour. A stop waits for install.py to finish its undo. The backend waits a day
longer, as it alerts on a site older than its own release. /etc/ccs/hold keeps the
machine on its release.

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

WAIT = {"web": 24, "backend": 48}
HOLD = lib.ETC / "hold"
SEEN = lib.UPGRADE_DIR / "seen"
UNSENT = lib.UPGRADE_DIR / "unsent"


def published_sums(version: int, env: dict[str, str]) -> bytes | None:
    """Return the release's SHA256SUMS, or None when the fetch fails."""
    nobody = ["setpriv", "--reuid=nobody", "--regid=nogroup", "--clear-groups"]
    curl = ["--no-new-privs", "curl", "--disable", "-fsSL", "-m", "120"]
    url = lib.release_url(version, "SHA256SUMS")
    command = [*nobody, *curl, url]
    with subprocess.Popen(command, stdout=subprocess.PIPE, env=env) as fetch:
        assert fetch.stdout is not None
        sums = fetch.stdout.read(SUMS_CAP + 1)
    return sums if fetch.returncode == 0 and len(sums) <= SUMS_CAP else None


def alert(role: str, text: str) -> None:
    """Post the text, or keep it for the next run when it cannot be posted."""
    lib.write(UNSENT, text)
    if lib.post_from_root(role, text):
        UNSENT.unlink()


def main() -> int:
    role = sys.argv[1] if len(sys.argv) == 2 else ""
    if role not in WAIT:
        print(__doc__, file=sys.stderr, end="")
        return 2
    if UNSENT.exists():
        alert(role, lib.read(UNSENT))
    if HOLD.exists():
        return 0
    env = lib.request_env(role)
    version = int(lib.INSTALLED_VERSION) + 1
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
    if count < WAIT[role]:
        return 0
    tag = tag_for(version)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    env["SUMS_SHA256"] = lib.sha256(sums)
    install = subprocess.run([lib.DEPLOY / "install.py", role, tag], env=env)
    if install.returncode == 0:
        return 0
    if install.returncode == lib.WENT_BACK:
        lib.write(SEEN, f"{seen} tried")
    elif count > WAIT[role]:
        return 1
    text = f"ccs upgrade: {tag} failed to install, {role} role"
    alert(role, f"{text}; see journalctl -u ccs-upgrade")
    return 1


if __name__ == "__main__":
    lib.main(main)
