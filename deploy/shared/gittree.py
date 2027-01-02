"""Read a git tree and write its files, for the deploy scripts."""

import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

from shared import lib

PLAIN_MODES = {b"100644", b"100755"}
PLAIN_NAME = re.compile(rb"[][A-Za-z0-9._/-]+")


def records(argv: list[str], **options) -> Iterator[bytes]:
    """Yield the NUL-ended records a command writes, then fail if it failed.

    A reader that stops early closes the pipe, which stops the command.
    """
    with subprocess.Popen(argv, stdout=subprocess.PIPE, **options) as command:
        assert command.stdout is not None
        rest = b""
        while chunk := command.stdout.read(65536):
            *done, rest = (rest + chunk).split(b"\0")
            yield from done
        if command.wait() != 0:
            raise OSError(f"git exited {command.returncode}")


def odd_entries(git_dir: str, tree: str) -> Iterator[bytes]:
    """Yield each entry that a review would not show as it is, as git lists it.

    That is a submodule, a link or any other entry but a plain file, a name of
    more than plain letters, or a .gitattributes, which changes what a checkout
    shows.
    """
    for record in records(["git", "-C", git_dir, "ls-tree", "-r", "-z", tree]):
        meta, _, name = record.partition(b"\t")
        if (
            meta.split(b" ")[0] not in PLAIN_MODES
            or not PLAIN_NAME.fullmatch(name)
            or name.rpartition(b"/")[2] == b".gitattributes"
        ):
            yield record


def check_tree_size(git_dir: Path, tree: str, entries: int, cap: int) -> None:
    """Raise Stop when the tree holds more entries, folders included, or bytes.

    It stops at the first entry past a cap, as a few objects can list without end.
    """
    count = total = 0
    for record in records(
        ["git", "-C", str(git_dir), "ls-tree", "-r", "-t", "-l", "-z", tree]
    ):
        length = record.partition(b"\t")[0].split()[3]
        count += 1
        # a folder's is -, and a missing object's BAD, on which git archive fails
        total += int(length) if length.isdigit() else 0
        if count > entries or total > cap:
            raise lib.Stop(f"{tree} holds more than {entries} entries or {cap} bytes")


def git_archive(git_dir: Path, tree: str, *paths: str) -> subprocess.Popen:
    """Start git archive of the tree, its tar on the process's stdout.

    Attributes come from an empty tree, so no .gitattributes can change a file.
    """
    git = ["git", "-C", str(git_dir)]
    none = lib.output(*git, "hash-object", "-t", "tree", "/dev/null").strip()
    archive = [*git, f"--attr-source={none}", "archive", "--worktree-attributes"]
    return subprocess.Popen([*archive, tree, *paths], stdout=subprocess.PIPE)


def untar(archive: subprocess.Popen, folder: Path) -> None:
    """Unpack the archive's tar into folder, and fail when either side fails."""
    lib.piped(archive, "tar", "-x", "-C", folder, "--no-same-owner")
