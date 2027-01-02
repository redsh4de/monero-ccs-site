"""fetch.py's folders, the proposals repository it fetches, and its actions."""

import os
import re
import shutil
import time
from pathlib import Path
from subprocess import CompletedProcess

from fake_server import FakeServer
from harness import DEPLOY, EXAMPLE, REPO, run


def git(repo: Path, *args: str) -> str:
    return run("git", "-C", repo, *args).stdout.strip()


def new_repository(repo: Path) -> None:
    run("git", "init", "-q", "-b", "master", repo)
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    git(repo, "commit", "-q", "--allow-empty", "-m", "init")


def merge(repo: Path, branch: str, name: str, text: str, request: str) -> None:
    """Add a file on a branch, and merge it as GitLab merges a merge request."""
    git(repo, "checkout", "-q", "-b", branch)
    (repo / name).write_text(text)
    git(repo, "add", "--", name)
    git(repo, "commit", "-q", "-m", f"add {name}")
    git(repo, "checkout", "-q", "master")
    message = f"Merge branch '{branch}' into 'master'\n\nAdd {name}\n\n"
    message += f"See merge request {request}"
    git(repo, "merge", "-q", "--no-ff", branch, "-m", message)


def cut_limit(deploy: Path) -> str:
    """Give merge_requests.py 1 s in this copy of deploy/; return its real limit."""
    module = deploy / "shared/merge_requests.py"
    text = module.read_text()
    line = re.search(r"^LIMIT = (\d+)$", text, re.M)
    module.write_text(text.replace(line[0], "LIMIT = 1"))
    return line[1]


class Fetcher:
    """A web server's fetch folders, and an origin with each example proposal."""

    def __init__(self, root: Path, server: FakeServer):
        self.server = server
        self.ccs = root / "ccs"
        (self.ccs / "in").mkdir(parents=True)
        (self.ccs / "fetch").mkdir()
        self.alerts = root / "run/alerts"
        self.work, self.origin = root / "work", root / "origin.git"
        new_repository(self.work)
        proposals = sorted((EXAMPLE / "proposals").glob("*.md"))
        for number, proposal in enumerate(proposals, 1):
            request = f"monero-project/ccs-proposals!{number}"
            merge(self.work, f"b{number}", proposal.name, proposal.read_text(), request)
        git(root, "clone", "-q", "--bare", str(self.work), str(self.origin))
        self.env = {
            "CCS_DIR": str(self.ccs),
            "GITLAB_API": server.api,
            "PROPOSALS_GIT": f"file://{self.origin}",
            "CREDENTIALS_DIRECTORY": str(server.credentials),
            "RUNTIME_DIRECTORY": str(root / "run"),
        }
        self.mrs(3)
        server.changes(3, [("idea.md", True), ("old.md", False)])

    def mrs(self, count: int) -> None:
        """Open merge requests count down to 1, newest first."""
        mrs = [{"iid": iid, "sha": f"{iid:040d}"} for iid in range(count, 0, -1)]
        self.server.set_merge_requests(mrs)

    def values(self, gitlab: int) -> None:
        """Push values whose gitlab line is this number, written now."""
        text = f"gitlab sha256={gitlab:064d}\nupdated {int(time.time())}\n"
        (self.ccs / "in/values").write_text(text)

    def fetch(self, refusal: str | None = None, **env: str) -> CompletedProcess[str]:
        env = {**self.env, **env}
        return run(DEPLOY / "web/fetch.py", refusal=refusal, env=env, timeout=200)

    def content(self) -> tuple[str, str]:
        """Return the proposals tree in use, and the merge requests."""
        merge_requests = (self.ccs / "in/open.json").read_text()
        return os.readlink(self.ccs / "in/repo"), merge_requests

    def tip(self) -> str:
        return git(self.origin, "rev-parse", "master")

    def tree(self, commit: str) -> str:
        """Return where this release exports a commit."""
        return str(self.ccs / f"fetch/trees/{REPO.name}-{commit}")

    def commit(self, name: str) -> None:
        shutil.copy(EXAMPLE / "proposals/example-funding.md", self.work / name)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", f"add {name}")
        git(self.work, "push", "-q", str(self.origin), "master")

    def rewrite(self) -> None:
        git(self.work, "commit", "-q", "--amend", "-m", "rewritten")
        git(self.work, "push", "-q", "-f", str(self.origin), "master")
