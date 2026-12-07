"""A web server's folders and actions, as update.py sees them."""

import json
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

from harness import DEPLOY, EXAMPLE, REPO, replaced, run

DIST = REPO / "dist"
# curl, with ccs.getmonero.org's requests sent to this machine's nginx
CURL_HERE = ["curl", "-sk", "--resolve", "ccs.getmonero.org:443:127.0.0.1"]
COMMIT = "0" * 39 + "7"
A = next(
    line.rpartition("address=")[2]
    for line in (EXAMPLE / "values").read_text().splitlines()
    if not line.endswith("address=-")
)
B = "8" + "B" * 94
C = "8" + "C" * 94


def as_pushed(text: str, updated: int) -> str:
    """Return the values with the lines that the backend's push ends them with."""
    return text + f"gitlab sha256={'0' * 64}\nupdated {updated}\n"


def lay_out(ccs: Path) -> None:
    """Lay out in ccs what fetch.py leaves: the example proposals and merge requests."""
    tree = ccs / "fetch/trees" / COMMIT
    merge_requests = ccs / "fetch/mr-0000000000000000"
    shutil.copytree(EXAMPLE / "proposals", tree / "proposals")
    (tree / "mr").mkdir()
    shutil.copy(EXAMPLE / "mr/merged.tsv", tree / "mr")
    merge_requests.mkdir()
    shutil.copy(EXAMPLE / "mr/open.json", merge_requests)
    (ccs / "in").mkdir(exist_ok=True)
    (ccs / "in/repo").symlink_to(tree)
    (ccs / "in/mr").symlink_to(merge_requests)


class WebServer:
    """A web server laid out as fetch.py leaves it, with its releases in lib/."""

    def __init__(self, root: Path):
        self.ccs = root / "ccs"
        self.lib = root / "lib"
        self.current = self.ccs / "current"
        self.pushed = int(time.time()) - 2000
        lay_out(self.ccs)

    def install(self, version: int, dist: Path = DIST) -> None:
        """Lay out a release as install.py does, and make it the current one."""
        release = self.lib / "releases" / str(version)
        shutil.rmtree(release, ignore_errors=True)
        shutil.copytree(dist, release / "dist")
        pycache = shutil.ignore_patterns("__pycache__")
        shutil.copytree(DEPLOY, release / "deploy", ignore=pycache)
        link = self.lib / "current"
        link.unlink(missing_ok=True)
        link.symlink_to(release)

    def push(self, raised: str = "10", edit: Callable[[str], str] | None = None):
        """Push the example values, one second newer than the last push."""
        self.pushed += 1
        text = replaced(
            (EXAMPLE / "values").read_text(),
            "proposal example-funding raised=10 ",
            f"proposal example-funding raised={raised} ",
        )
        text = as_pushed(text, self.pushed)
        (self.ccs / "in/values").write_text(edit(text) if edit else text)

    def update(self, refusal: str | None = None, **env: str) -> CompletedProcess[str]:
        script = self.lib / "current/deploy/web/update.py"
        return run(script, refusal=refusal, env={"CCS_DIR": str(self.ccs), **env})

    def applied(self) -> int:
        values = (self.ccs / "state/values").read_text().splitlines()
        return int(next(line for line in values if line.startswith("updated "))[8:])

    def served(self, key: str) -> object:
        return json.loads(self.page("status.json"))[key]

    def raised(self) -> float:
        rows = json.loads(self.page("index.php/projects"))["data"]
        title = "Example funding &amp; fees"
        return next(row["raised_amount"] for row in rows if row["title"] == title)

    def tree(self) -> str:
        return os.readlink(self.current)

    def trees(self) -> int:
        return len(list((self.ccs / "site").iterdir()))

    def open_boxes(self) -> int:
        pages = (self.current / "proposals").glob("*.html")
        return sum("/qr/" in page.read_text() for page in pages)

    def page(self, path: str) -> str:
        return (self.current / path).read_text()
