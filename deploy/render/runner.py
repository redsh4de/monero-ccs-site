"""Lay out the render's input and run the render, the same way on both servers."""

import os
import re
import shutil
import tempfile
from pathlib import Path

from checks import address_list, values
from checks.common import read_capped
from shared import config, lib

# all that render.py may write; the rest of the site is the release's own files
PAGE = re.compile(r"([a-z-]+/)?[^/]+\.html|feed\.xml|index\.php/projects|qr/[^/]+\.png")
# enough for 2,000 proposals on a small server, and half of what a publish run may take
RENDER_SECONDS = 300


def verify_list(path: Path) -> None:
    """Write the signed address list to path, or an empty list if it fails.

    An empty list closes every donation box, so no unsigned address shows.
    """
    listed = os.path.exists(config.ADDRESS_LIST) and lib.checked(
        address_list.check, config.ADDRESS_SIGNERS, config.ADDRESS_LIST
    )
    path.write_text(listed or "")


def write_values(checked_values: Path, in_dir: Path, verified: Path) -> str:
    """Write the render's values, addresses and site into in_dir; return their hash."""
    shutil.copyfile(verified, in_dir / "addresses")
    lib.write(in_dir / "site", config.SITE)
    data = read_capped(str(checked_values), values.VALUES_CAP, "values")
    addresses = address_list.for_proposals(str(verified))
    (in_dir / "values").write_text(values.apply_list(data, addresses))
    written = [(in_dir / name).read_bytes() for name in ("values", "addresses", "site")]
    return lib.sha256(b"".join(written))


def confined(writes: str, *reads: object) -> list[str]:
    """Return a command's prefix that lets it use the files of these folders only."""
    rules = [f"execute,read-dir,read-file:{folder}" for folder in reads]
    rules.append(f"make-dir,make-reg,truncate,write-file:{writes}")
    prefix = ["setpriv", "--no-new-privs", "--landlock-access", "fs"]
    for rule in rules:
        prefix += ["--landlock-rule", f"path-beneath:{rule}"]
    return prefix


def render(release: Path, in_dir: Path, out: Path) -> None:
    """Render in_dir into out, beside the release's own files.

    out must not exist yet. A failed render raises Stop.
    """
    dist = release / "dist"
    script = release / "deploy/render/render.py"
    shutil.copytree(dist, out, ignore=shutil.ignore_patterns("templates"))
    with tempfile.TemporaryDirectory() as pages, open(f"{out}.spans", "w") as spans:
        # a flaw in the render must reach no secret, and nothing its pages are checked by
        limits = confined(pages, "/proc", "/usr", release, in_dir)
        try:
            lib.run(
                *("timeout", RENDER_SECONDS, *limits),
                *(script, in_dir, dist / "templates", pages),
                stdout=spans,
            )
        except lib.FAILED as error:
            text = f"the render failed, or took more than {RENDER_SECONDS} s"
            raise lib.Stop(text) from error
        for path in Path(pages).rglob("*"):
            name = path.relative_to(pages).as_posix()
            if path.is_dir():
                continue
            if not PAGE.fullmatch(name):
                raise lib.Stop(f"the render wrote {name!a}, which is no page")
            (out / name).parent.mkdir(exist_ok=True)
            # x, so no page replaces a file of the release
            with open(out / name, "xb") as page:
                page.write(path.read_bytes())
