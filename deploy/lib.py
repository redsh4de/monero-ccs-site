"""Steps the deploy scripts share."""

import glob
import hashlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable, Mapping
from typing import Any
from pathlib import Path

import gittree
from guards import values
from guards.common import Reject, read_capped
from guards.release import TAR_CAP, release_name, tag_for

DEPLOY = Path(__file__).resolve().parent
# an installed DEPLOY is releases/<N>/deploy, so the release's folder name is its number
INSTALLED_DIR = DEPLOY.parent
INSTALLED_VERSION = INSTALLED_DIR.name
# defaults for ccs.getmonero.org, which /etc/ccs/config overrides
CCS_DIR = Path(os.environ.get("CCS_DIR", "/var/lib/ccs"))
GITLAB_API = os.environ.get(
    "GITLAB_API",
    "https://repo.getmonero.org/api/v4/projects/monero-project%2Fccs-proposals",
)
PROPOSALS_GIT = os.environ.get(
    "PROPOSALS_GIT", "https://repo.getmonero.org/monero-project/ccs-proposals.git"
)
RELEASES = os.environ.get(
    "RELEASES", "https://github.com/redsh4de/monero-ccs-site/releases"
)
SITE = os.environ.get("SITE", "https://ccs.getmonero.org")
ETC = Path("/etc/ccs")
RELEASE_SIGNERS = ETC / "release-signers.gpg"
ADDRESS_SIGNERS = ETC / "address-signers.gpg"
ADDRESS_LIST = ETC / "addresses.txt"
IN_DIR = CCS_DIR / "in"
WEB_STATE_DIR = CCS_DIR / "state"
UPGRADE_DIR = Path("/var/lib/ccs-upgrade")
# the monitor keeps only the release that the site runs
SITE_RELEASES = Path("/var/lib/ccs-monitor/releases")
# mktemp's template for a push in flight, in IN_DIR
PUSH_TEMPLATE = "values.XXXXXX"
# TAR_CAP counts an archive's file bytes. GNU tar adds at most 6 KiB to each entry, for
# its header, a long name and padding, and 11 KiB at the end. Nothing caps the entries:
# 10,000 is headroom over the 112 or so of dist and deploy that a build packs.
RELEASE_DOWNLOAD_CAP = TAR_CAP + 10_000 * 6 * 1024 + 11 * 1024
RENDER_PYTHON = ["python3", "-I", "-B"]


class Stop(Exception):
    """A failure that ends the script with its message and exit 1."""


# what a failed step raises
FAILED = (OSError, subprocess.SubprocessError, Stop, Reject)
WENT_BACK = 3


def log(message: str) -> None:
    """Write the message to stderr, for the journal."""
    print(message, file=sys.stderr, flush=True)


def log_failed(error: BaseException) -> None:
    """Log a failed step in one line, after the script's name."""
    log(f"{Path(sys.argv[0]).name}: {error}")


def main(steps: Callable[[], int | None]) -> None:
    """Run the script's steps; a failed step logs one line and exits 1."""
    # a stop from systemd raises, so finally blocks run as on any other exit
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        sys.exit(steps() or 0)
    except FAILED as error:
        log_failed(error)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)


def line_buffered() -> None:
    """Write each line of stdout at once, in order with the commands' output."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)


def run(*command: object, **options) -> subprocess.CompletedProcess:
    """Run a command, and raise CalledProcessError when it fails."""
    return subprocess.run(list(map(str, command)), check=True, **options)


def succeeds(*command: object, **options) -> bool:
    """Run a command, and return whether it exited 0."""
    return subprocess.run(list(map(str, command)), **options).returncode == 0


def output(*command: object, **options) -> str:
    """Run a command, and return its output as text."""
    return run(*command, stdout=subprocess.PIPE, text=True, **options).stdout


def checked(check: Callable, *arguments: object, refused: Any = None) -> Any:
    """Return what a check of guards/ returns, or refused, after logging why."""
    try:
        return check(*(str(a) if isinstance(a, Path) else a for a in arguments))
    except Reject as reason:
        if reason.args[0]:
            # a refusal may quote an input, so it is escaped for the terminal
            log(ascii(reason.args[0])[1:-1])
    # a check that crashes refuses too
    except Exception:
        traceback.print_exc()
    return refused


def accepts(check: Callable, *arguments: object) -> bool:
    """Run a check of guards/, and return whether it accepts."""
    return checked(check, *arguments, refused=False) is not False


def read(path: Path) -> str:
    """Return a small file's text without its last newline, or "" without one.

    A byte that isn't UTF-8 reads as U+FFFD, so an unchecked file can't crash a reader.
    """
    try:
        return path.read_text(errors="replace").removesuffix("\n")
    except OSError:
        return ""


def write(path: Path, text: str) -> None:
    path.write_text(f"{text}\n")


def has_data(path: Path) -> bool:
    """Return whether the file exists and is not empty."""
    return path.exists() and path.stat().st_size > 0


def remove(path: Path) -> None:
    """Delete a file, link or folder, and do nothing when it is missing."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def rename_synced(source: Path, target: Path) -> None:
    """Rename source to target once it is on disk, as later runs trust the name."""
    run("sync", "-f", source)
    source.rename(target)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def release_url(version: int, name: str, host: str = RELEASES) -> str:
    return f"{host}/download/{tag_for(version)}/{name}"


def get_release(version: int, folder: Path, host: str = RELEASES) -> None:
    """Download the release's three files from host into folder, or raise Stop."""
    limits = ["--max-time", "600", "--max-filesize", RELEASE_DOWNLOAD_CAP]
    try:
        for name in ["SHA256SUMS", "SHA256SUMS.asc", release_name(version)]:
            url = release_url(version, name, host)
            run("curl", "--disable", "-fsS", "-L", *limits, "-o", folder / name, url)
    except FAILED as error:
        raise Stop(f"can't download {tag_for(version)}") from error


def get_merge_requests(out: Path, cache: Path, **options) -> None:
    """Write GitLab's open merge requests into out with mrs.py, in at most 420 s.

    The files each one adds stay in cache, so a run cut short helps the next.
    """
    run("timeout", "420", DEPLOY / "mrs.py", GITLAB_API, out, cache, **options)


def verify_list(path: Path) -> None:
    """Write the signed address list to path, or an empty list if it fails.

    An empty list closes every donation box, so no unsigned address shows.
    """
    listed = os.path.exists(ADDRESS_LIST) and checked(
        values.check_addresses, ADDRESS_SIGNERS, ADDRESS_LIST
    )
    path.write_text(listed or "")


def render_values(checked_values: Path, in_dir: Path, verified: Path) -> str:
    """Write the render's values, addresses and site into in_dir.

    Return their hash, without the values' time, which every push changes.
    """
    shutil.copyfile(verified, in_dir / "addresses")
    write(in_dir / "site", SITE)
    data = read_capped(str(checked_values), values.VALUES_CAP, "values")
    addresses = values.proposal_addresses(str(verified))
    (in_dir / "values").write_text(values.apply_list(data, addresses))
    lines = "".join(
        line
        for name in ["values", "addresses", "site"]
        for line in (in_dir / name).read_text().splitlines(keepends=True)
        if not values.UPDATED.fullmatch(line.rstrip("\n"))
    )
    return sha256(lines.encode())


def render(release: Path, in_dir: Path, out: Path) -> None:
    """Copy the release's dist, without its templates, into out; render in_dir there.

    out must not exist yet. A failed render raises Stop.
    """
    dist = release / "dist"
    shutil.copytree(dist, out)
    shutil.rmtree(out / "templates", ignore_errors=True)
    script = release / "deploy/render/render.py"
    command = [*RENDER_PYTHON, script, in_dir, dist / "templates", out]
    seconds = 300
    try:
        run("timeout", seconds, *command)
    except FAILED as error:
        raise Stop(f"the render failed, or took more than {seconds} s") from error


def status_py(
    release: Path, *arguments: object, **options
) -> subprocess.CompletedProcess:
    """Run the release's status.py, and raise CalledProcessError when it fails."""
    script = release / "deploy/render/status.py"
    return run(*RENDER_PYTHON, script, *arguments, **options)


def swap(target: Path, link: Path) -> None:
    """Point the link at the target in one rename, so it never goes missing."""
    temporary = Path(f"{link}.tmp")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target)
    temporary.replace(link)


def keep(prefix: str, first: Path | str, second: Path | str) -> None:
    """Delete every path that starts with prefix, except first and second."""
    for path in glob.glob(glob.escape(prefix) + "*"):
        if path not in (str(first), str(second)):
            remove(Path(path))


def credential(name: str, env: Mapping[str, str] = os.environ) -> str:
    """Return the text of the systemd credential name, or ""."""
    folder = env.get("CREDENTIALS_DIRECTORY", "/nonexistent")
    return read(Path(folder, name)).strip()


def request_url(name: str, *curl: str, env: Mapping[str, str] = os.environ) -> bool:
    """Request the URL held in the credential name; False without one.

    The URL reaches curl on stdin, so ps never shows it.
    """
    url = credential(name, env)
    if not url:
        return False
    command = ["curl", "--disable", "-fsS", "-m", "20", "-K", "-", *curl]
    quiet = {"stdout": subprocess.DEVNULL, "text": True, "env": env}
    return succeeds(*command, input=f"url = {url}\n", **quiet)


def post_alert(message: str, outbox: Path, env: Mapping[str, str] = os.environ) -> bool:
    """Post the message to the alert URL through the file outbox; False when it fails.

    curl reads a message that starts with @ as a file name, so it goes in a file.
    """
    write(outbox, message)
    try:
        return request_url("alert_url", "--data-binary", f"@{outbox}", env=env)
    finally:
        outbox.unlink()


def request_env(role: str) -> dict[str, str]:
    """Return the environment for the role's requests, the backend's through Tor."""
    env = dict(os.environ)
    if role == "backend":
        env = {k: v for k, v in env.items() if not k.lower().endswith("_proxy")}
        # the backend reaches out through Tor, so no service learns its address
        env["ALL_PROXY"] = "socks5h://localhost/run/tor/socks"
    return env


def post_from_root(role: str, message: str) -> bool:
    """Post the message to the alert URL in /etc/ccs; False when it fails."""
    env = {**request_env(role), "CREDENTIALS_DIRECTORY": str(ETC)}
    with tempfile.TemporaryDirectory() as folder:
        return post_alert(message, Path(folder, "outbox"), env)


def check_tree_size(git_dir: Path, tree: str, entries: int, size: int) -> None:
    """Raise Stop when the tree holds more entries, folders included, or bytes."""
    try:
        fits = gittree.size(str(git_dir), tree, entries, size)
    except Exception:
        fits = False
    if not fits:
        raise Stop(
            f"{tree} can't be listed, or holds more than {entries} entries "
            f"or {size} bytes"
        )


def git_archive(git_dir: Path, tree: str, *paths: str) -> subprocess.Popen:
    """Start git archive of the tree, its tar on the process's stdout.

    Attributes come from an empty tree, so no .gitattributes can change a file.
    """
    git = ["git", "-C", str(git_dir)]
    none = output(*git, "hash-object", "-t", "tree", "/dev/null").strip()
    archive = [*git, f"--attr-source={none}", "archive", "--worktree-attributes"]
    return subprocess.Popen([*archive, tree, *paths], stdout=subprocess.PIPE)


def piped(first: subprocess.Popen, *command: object) -> None:
    """Run the command on the output of first, and fail when either fails."""
    with first:
        run(*command, stdin=first.stdout)
    if first.returncode != 0:
        raise subprocess.CalledProcessError(first.returncode, first.args)


def untar(archive: subprocess.Popen, folder: Path) -> None:
    """Unpack the archive's tar into folder, and fail when either side fails."""
    piped(archive, "tar", "-x", "-C", folder, "--no-same-owner")


def export_tree(git_dir: Path, commit: str, folder: Path) -> None:
    """Write the commit's files, and the merge request behind each, into folder.

    Its caps, 2000 files and 4 MB, are about 6 and 3 times the proposals of 2026.
    """
    check_tree_size(git_dir, commit, 2000, 4000000)
    (folder / "proposals").mkdir(parents=True, exist_ok=True)
    (folder / "mr").mkdir(parents=True, exist_ok=True)
    untar(git_archive(git_dir, commit), folder / "proposals")
    with open(folder / "mr/merged.tsv", "wb") as merged:
        merged.writelines(line + b"\n" for line in gittree.merges(str(git_dir), commit))
