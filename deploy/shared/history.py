"""The proposals at one commit, and the merge requests that brought them."""

import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

from shared.config import PROPOSALS
from shared.gittree import check_tree_size, git_archive, records, untar

MERGE = re.compile(f"See merge request {PROPOSALS}!([0-9]+)".encode())
# the bytes git quotes in a name; merged.tsv leaves such names out
QUOTED = re.compile(rb'[\x00-\x1f\x7f"\\]')


def merges(git_dir: str, commit: str) -> Iterator[bytes]:
    """Yield a line for each root .md file: how it came to its name.

    That is the merge request that added it, the day of the merge, the file's name, and
    each name it had before. A file added again maps to its newest merge.
    """
    git = ["git", "-C", git_dir]
    diff = ["timeout", "300", *git, "diff-tree", "--stdin", "--root", "-z", "-M"]
    diff += ["--diff-merges=first-parent", "--diff-filter=AR", "--name-status"]
    unknown = [b"", b""]
    # each name, to its merge request and day, and then its former names
    added: dict[bytes, list[bytes]] = {}
    merge = unknown
    history = [*git, "rev-list", "--reverse", "--first-parent", commit]
    with subprocess.Popen(history, stdout=subprocess.PIPE) as commits:
        # each commit is a slash, its day and its message, then an A and a name for
        # each file added, and an R, the old name and the new one for each renamed
        tokens = records([*diff, "--format=/%cs%n%B"], stdin=commits.stdout)
        for token in tokens:
            if token.startswith(b"/"):
                day, *lines = token.removeprefix(b"/").split(b"\n")
                found = [m[1] for m in map(MERGE.fullmatch, lines) if m]
                merge = [found[-1], day] if found else unknown
            elif token.strip() == b"A":
                name = next(tokens)
                added[name] = merge if merge[0] else added.get(name, unknown)
            else:
                old = next(tokens)
                added[next(tokens)] = [*added.get(old, unknown), old]
    if commits.returncode != 0:
        raise OSError(f"git exited {commits.returncode}")
    for name in records([*git, "ls-tree", "-z", "--name-only", commit]):
        number, day, *former = added.get(name, unknown)
        if name.endswith(b".md") and not any(map(QUOTED.search, [name, *former])):
            yield b"\t".join([number, day, name, *former])


def export_tree(git_dir: Path, commit: str, folder: Path) -> None:
    """Write the commit's files, and the merge request behind each, into folder.

    Its caps, 5000 files and 10 MB, are about 15 and 6 times the proposals of 2026. The
    monitor's unit writes no file over 10 MB either.
    """
    check_tree_size(git_dir, commit, 5000, 10000000)
    (folder / "proposals").mkdir(parents=True, exist_ok=True)
    (folder / "mr").mkdir(parents=True, exist_ok=True)
    untar(git_archive(git_dir, commit), folder / "proposals")
    with open(folder / "mr/merged.tsv", "wb") as merged:
        merged.writelines(line + b"\n" for line in merges(str(git_dir), commit))
