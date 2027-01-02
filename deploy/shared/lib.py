"""Run commands, write files and end a script, for the deploy scripts."""

import glob
import hashlib
import io
import shutil
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from checks.common import Reject


class Stop(Exception):
    """A failure that ends the script with its message and exit 1."""


# what a failed step raises
FAILED = (OSError, subprocess.SubprocessError, Stop, Reject)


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
    """Return what a check of checks/ returns, or refused, after logging why."""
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
    """Run a check of checks/, and return whether it accepts."""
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


def piped(first: subprocess.Popen, *command: object) -> None:
    """Run the command on the output of first, and fail when either fails."""
    with first:
        run(*command, stdin=first.stdout)
    if first.returncode != 0:
        raise subprocess.CalledProcessError(first.returncode, first.args)
