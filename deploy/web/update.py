#!/usr/bin/python3 -I
"""Render the fetched content and pushed values into the site nginx serves.

Exit: 0 when the site is current, 1 on a failure; the last good site stays.
"""

import json
import os
import shutil
import tempfile
from pathlib import Path

# the physical path, so a run that overlaps an install stays in one release
MODULES = Path(__file__).resolve().parents[1] / "modules.py"
exec(compile(MODULES.read_bytes(), MODULES, "exec"), {"__file__": str(MODULES)})
import lib
from guards import site, values
from inputs import read_merge_requests

WORK_DIR = lib.CCS_DIR / "work"


def check_new_values() -> None:
    """Write state/values.new from the push when guards/values.py accepts it.

    Otherwise it holds the values applied last.
    """
    applied, new = lib.WEB_STATE_DIR / "values", lib.WEB_STATE_DIR / "values.new"
    applied.touch()
    pushed, verified = lib.IN_DIR / "values", WORK_DIR / "addresses"
    accepted = lib.checked(values.checked, pushed, applied, verified)
    if accepted is None:
        shutil.copyfile(applied, new)
    else:
        new.write_text(accepted)


def lay_out_inputs(repo: Path) -> None:
    (WORK_DIR / "in/proposals").symlink_to(repo / "proposals")
    # a copy, as a fetch can replace the file during this run
    shutil.copyfile(lib.IN_DIR / "open.json", WORK_DIR / "in/mr/open.json")
    (WORK_DIR / "in/mr/merged.tsv").symlink_to(repo / "mr/merged.tsv")


def render_site(commit: str) -> None:
    """Render the site and its status.json into WORK_DIR/out."""
    out = WORK_DIR / "out"
    lib.render(lib.INSTALLED_DIR, WORK_DIR / "in", out)
    status = {
        "release": int(lib.INSTALLED_VERSION),
        "commit": commit,
        "merge_requests": read_merge_requests(WORK_DIR / "in/mr"),
    }
    text = json.dumps(status, ensure_ascii=False)
    (out / "status.json").write_text(text, encoding="utf-8")
    hosts = lib.DEPLOY / "site-hosts"
    if not lib.accepts(site.check_site, out, WORK_DIR / "addresses", hosts):
        raise lib.Stop(
            "the render shows an address or a link it may not, so the site stays"
        )


def apply_values() -> None:
    lib.rename_synced(lib.WEB_STATE_DIR / "values.new", lib.WEB_STATE_DIR / "values")


def switch_site() -> None:
    """Apply the new values, and point nginx's link at a new copy of WORK_DIR/out.

    Unchanged files stay hard links to the current site, so they keep their time, and
    browsers their copies.
    """
    current = os.path.realpath(lib.CCS_DIR / "live")
    site = os.path.realpath(lib.CCS_DIR / "site")
    new = Path(tempfile.mkdtemp(dir=site))
    new.chmod(0o755)
    link = f"--link-dest={current}"
    lib.run("rsync", "-r", "--perms", "--checksum", link, f"{WORK_DIR}/out/", f"{new}/")
    # on disk before it goes live, so a crash cannot serve an empty file
    lib.run("sync", "-f", new)
    # the pins are saved before the site shows their addresses
    apply_values()
    lib.swap(new, lib.CCS_DIR / "live")
    lib.keep(f"{site}/", new, current)


def update() -> None:
    for folder in [lib.WEB_STATE_DIR, lib.CCS_DIR / "site"]:
        folder.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    (WORK_DIR / "in/mr").mkdir(parents=True)

    lib.verify_list(WORK_DIR / "addresses")
    check_new_values()

    if (
        not (lib.IN_DIR / "repo").is_symlink()
        or not (lib.IN_DIR / "open.json").exists()
    ):
        lib.log("no content fetched yet")
        return
    repo = Path(os.path.realpath(lib.IN_DIR / "repo"))
    # in/repo points at fetch/trees/<commit>
    commit = repo.name
    lay_out_inputs(repo)
    merge_requests = lib.sha256((WORK_DIR / "in/mr/open.json").read_bytes())
    try:
        values_sum = lib.render_values(
            lib.WEB_STATE_DIR / "values.new", WORK_DIR / "in", WORK_DIR / "addresses"
        )
    except lib.FAILED as error:
        raise lib.Stop("can't build the render's values") from error

    inputs = f"{lib.INSTALLED_VERSION}\n{repo}\n{merge_requests}\n{values_sum}\n"
    inputs_hash = lib.sha256(inputs.encode())
    if inputs_hash != lib.read(lib.WEB_STATE_DIR / "rendered"):
        render_site(commit)
        switch_site()
        lib.write(lib.WEB_STATE_DIR / "rendered", inputs_hash)
    else:
        apply_values()
    shutil.rmtree(WORK_DIR)


if __name__ == "__main__":
    lib.main(update)
