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
MODULES = Path(__file__).resolve().parents[1] / "shared/modules.py"
exec(compile(MODULES.read_bytes(), MODULES, "exec"), {"__file__": str(MODULES)})
from checks import site, values
from render import runner
from render.inputs import read_merge_requests
from shared import config, lib

WORK_DIR = config.CCS_DIR / "work"


def check_new_values() -> None:
    """Write state/values.new from the push when checks/values.py accepts it.

    Otherwise it holds the values applied last.
    """
    applied, new = config.WEB_STATE_DIR / "values", config.WEB_STATE_DIR / "values.new"
    applied.touch()
    pushed, verified = config.IN_DIR / "values", WORK_DIR / "addresses"
    accepted = lib.checked(values.checked, pushed, applied, verified)
    if accepted is None:
        shutil.copyfile(applied, new)
    else:
        new.write_text(accepted)


def lay_out_inputs(repo: Path) -> None:
    """Copy the render's input, which a fetch can replace during this run."""
    shutil.copytree(repo, WORK_DIR / "in", symlinks=True)
    shutil.copyfile(config.IN_DIR / "open.json", WORK_DIR / "in/mr/open.json")


def render_site(commit: str) -> None:
    """Render the site and its status.json into WORK_DIR/out."""
    out = WORK_DIR / "out"
    runner.render(config.INSTALLED_DIR, WORK_DIR / "in", out)
    status = {
        "release": int(config.INSTALLED_VERSION),
        "commit": commit,
        "merge_requests": read_merge_requests(WORK_DIR / "in/mr"),
    }
    text = json.dumps(status, ensure_ascii=False)
    (out / "status.json").write_text(text, encoding="utf-8")
    if not lib.accepts(site.check_site, out, WORK_DIR / "in"):
        raise lib.Stop(
            "the render shows an address or a link it may not, so the site stays"
        )


def apply_values() -> None:
    lib.rename_synced(
        config.WEB_STATE_DIR / "values.new", config.WEB_STATE_DIR / "values"
    )


def switch_site() -> None:
    """Apply the new values, and point nginx's link at WORK_DIR/out, moved to site/."""
    current = os.path.realpath(config.CCS_DIR / "live")
    site = os.path.realpath(config.CCS_DIR / "site")
    new = Path(tempfile.mkdtemp(dir=site))
    lib.rename_synced(WORK_DIR / "out", new)
    # the pins are on disk before the site shows their addresses
    apply_values()
    lib.run("sync", "-f", config.WEB_STATE_DIR)
    lib.swap(new, config.CCS_DIR / "live")
    lib.keep(f"{site}/", new, current)


def publish() -> None:
    for folder in [config.WEB_STATE_DIR, config.CCS_DIR / "site"]:
        folder.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    WORK_DIR.mkdir()

    runner.verify_list(WORK_DIR / "addresses")
    check_new_values()

    if (
        not (config.IN_DIR / "repo").is_symlink()
        or not (config.IN_DIR / "open.json").exists()
        or not lib.has_data(config.WEB_STATE_DIR / "values.new")
    ):
        lib.log("no content or values yet")
        return
    repo = Path(os.path.realpath(config.IN_DIR / "repo"))
    # in/repo points at fetch/trees/<release>-<commit>
    commit = repo.name.rpartition("-")[2]
    lay_out_inputs(repo)
    merge_requests = lib.sha256((WORK_DIR / "in/mr/open.json").read_bytes())
    try:
        values_sum = runner.write_values(
            config.WEB_STATE_DIR / "values.new", WORK_DIR / "in", WORK_DIR / "addresses"
        )
    except lib.FAILED as error:
        raise lib.Stop("can't build the render's values") from error

    inputs = f"{config.INSTALLED_VERSION}\n{repo}\n{merge_requests}\n{values_sum}\n"
    inputs_hash = lib.sha256(inputs.encode())
    if inputs_hash != lib.read(config.WEB_STATE_DIR / "rendered"):
        render_site(commit)
        switch_site()
        lib.write(config.WEB_STATE_DIR / "rendered", inputs_hash)
    else:
        apply_values()
    shutil.rmtree(WORK_DIR)


def arrived() -> list[tuple[int, int]]:
    """Return what tells each file of the last push and fetch from the one before."""
    paths = [config.IN_DIR / name for name in ("values", "repo", "open.json")]
    found = [path.lstat() for path in paths if os.path.lexists(path)]
    return [(file.st_ino, file.st_ctime_ns) for file in found]


def main() -> None:
    """Publish until nothing new came in meanwhile.

    systemd starts no second run for a push or a fetch that ends during this one.
    """
    seen = None
    while seen != (now := arrived()):
        seen = now
        publish()


if __name__ == "__main__":
    lib.main(main)
