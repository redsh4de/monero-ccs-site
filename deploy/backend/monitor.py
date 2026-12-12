#!/usr/bin/python3 -I
"""Check the live site against its sources and a render of its release.

Exit: 0 when the run ends, whatever it found, and 1 when it crashes or times out; it
reports through alerts.
"""

import calendar
import contextlib
import glob
import os
import secrets
import shutil
import subprocess
import time
import traceback
import urllib.parse
from pathlib import Path

# the physical path, so a run that overlaps an install stays in one release
MODULES = Path(__file__).resolve().parents[1] / "modules.py"
exec(compile(MODULES.read_bytes(), MODULES, "exec"), {"__file__": str(MODULES)})
import lib  # noqa: E402
from alerts import Alerts  # noqa: E402
from guards import keys, site, snapshot, values  # noqa: E402
from guards.release import unpack_release  # noqa: E402
from guards.common import Reject, read_capped  # noqa: E402

STATE_DIR = Path(os.environ["STATE_DIRECTORY"])
RUN_DIR = STATE_DIR / "run"
STATUS = RUN_DIR / "status.json"
EXPECTED_DIR = STATE_DIR / "expected"
CHECKOUT = Path(os.environ["CCS_BACK"], "proposals")
BACKEND_VALUES = Path("/var/lib/ccs-backend/values")
# what Tor Browser 16, on Firefox ESR 153, asks for a page, so the web server cannot
# single out the monitor by them; keep it to each Tor Browser major release
BROWSER_AGENT = "Mozilla/5.0 (Windows NT 10.0; rv:153.0) Gecko/20100101 Firefox/153.0"
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
BROWSER = ["--compressed", "-A", BROWSER_AGENT, "-H", f"Accept: {BROWSER_ACCEPT}"]
BROWSER += ["-H", "Accept-Language: en-US,en;q=0.5"]
# a hostile file must fit in memory twice, for the compare, under MemoryMax=1G
DOWNLOAD = "--disable -fsS --max-time 60 --max-filesize 200000000".split()
GIT = ["git", "-C", str(CHECKOUT)]
MRS_DIFFER = "the site's merge requests differ from GitLab's"
NO_GITLAB = (
    "GitLab's merge request API doesn't answer, so the site's merge requests are"
    " unverified"
)
ALWAYS = [
    "index.html",
    "ideas/index.html",
    "funding-required/index.html",
    "work-in-progress/index.html",
    "completed-proposals/index.html",
    "donate/index.html",
    "index.php/projects",
    "feed.xml",
]
# files compared in turn on each run, beside those compared on every run
SAMPLE = 10
# the web server fetches hourly, by ccs-fetch.timer, so the site may lag by an hour
LAG = 3600
# one time for the whole run, so each hold and repeat counts from its start
NOW = int(time.time())
ALERTS = Alerts.in_memory(NOW)


class Ended(Exception):
    """A failed requirement, which ends the run early."""


def check(name: str, failing: bool, text: str, hold: int = 600) -> None:
    """Record a check, which alerts after hold seconds of failing, then once a day.

    The default hold of 10 minutes is the second failing run.
    """
    ALERTS.check(name, failing, hold, repeat=86400, text=f"ccs monitor: {text}")


def require[T](name: str, value: T | None, text: str) -> T:
    """Record a check that fails on None or False, end the run then, else return value."""
    if value is None or value is False:
        check(name, True, text)
        raise Ended
    check(name, False, text)
    return value


def fetch_url(url: str, file: Path, circuit: str, *curl: str, **options) -> bool:
    """Download one file through Tor, on a circuit of its own for each proxy user."""
    proxy = ["--proxy-user", f"{circuit}:x"]
    return lib.succeeds("curl", *DOWNLOAD, *proxy, *curl, "-o", file, url, **options)


def status_py(release: Path, *arguments: str | Path) -> bytes:
    """Run that release's status.py, and return its output.

    Its errors may quote the site's data, so they are logged escaped.
    """
    try:
        return lib.status_py(release, *arguments, capture_output=True).stdout
    except subprocess.CalledProcessError as error:
        lib.log(ascii(error.stderr.decode(errors="replace"))[1:-1])
        raise


def check_keys() -> None:
    """Alert on a signing key that expires soon.

    It runs first, as it does not depend on the site.
    """
    text, expiring = "", False
    try:
        keys.expiring([str(lib.RELEASE_SIGNERS), str(lib.ADDRESS_SIGNERS)])
    except Reject as reason:
        text, expiring = str(reason), True
    # a check that crashes alerts too
    except Exception:
        traceback.print_exc()
        text, expiring = "the check of the signing keys crashed", True
    check("key-expiry", expiring, text)


def read_expiry() -> bytes:
    """Return when the certificate that served status.json expires, as curl says.

    curl lists that certificate first.
    """
    for line in (RUN_DIR / "certs").read_bytes().split(b"\n"):
        if line.startswith(b"Expire date:"):
            return line.removeprefix(b"Expire date:")
    return b""


def check_certificate() -> None:
    """Alert 14 days before the site's TLS certificate expires."""
    try:
        parsed = time.strptime(read_expiry().decode(), "%b %d %H:%M:%S %Y GMT")
        expiry = calendar.timegm(parsed)
        day = time.strftime("%Y-%m-%d", time.gmtime(expiry))
    except ValueError:
        # a date that is missing or cannot be read counts as expired, so it alerts
        expiry, day = 0, "an unknown day"
    # ACME clients renew about 30 days ahead, so 14 days left is two weeks of failures
    expiring = expiry <= NOW + 14 * 86400
    check("cert-expiry", expiring, f"the site's certificate expires on {day}")


def read_status(circuit: str) -> tuple[int, str, bytes]:
    """Return the release and commit that the site's status.json names, and the file.

    The web server is not trusted, so guards/snapshot.py checks both fields.
    """
    with open(RUN_DIR / "certs", "w") as certs:
        url = f"{lib.SITE}/status.json"
        fetched = fetch_url(url, STATUS, circuit, "-w", "%{certs}", stdout=certs)
    if fetched:
        check_certificate()
    cap = snapshot.STATUS_CAP
    data = lib.checked(read_capped, STATUS, cap, "status") if fetched else b""
    names: tuple[int, str] | None = (
        lib.checked(snapshot.check_status, data) if data else None
    )
    release, commit = require("status", names, "status.json is missing or malformed")
    return release, commit, data


def get_verified_release(version: int) -> Path | None:
    """Return the release's folder, downloaded and verified as the install does.

    Return None when it does not download or verify.
    """
    release = STATE_DIR / "releases" / str(version)
    if release.is_dir():
        return release
    download, tree = RUN_DIR / "download", RUN_DIR / "tree"
    download.mkdir()
    try:
        lib.get_release(version, download)
    except lib.FAILED as error:
        lib.log_failed(error)
        return None
    keyring = lib.RELEASE_SIGNERS
    if not lib.accepts(unpack_release, download, keyring, version, tree):
        return None
    lib.rename_synced(tree, release)
    return release


def is_recent_enough(version: int, release: Path) -> bool:
    """Return whether the site's release may run beside this one.

    It may be this one or newer, or older by only backend/, signer/ and the docs.
    So the site cannot fall back to a fixed bug, and no older render runs here.
    """
    if version >= int(lib.INSTALLED_VERSION):
        return True
    differ = ["diff", "-rq", "-x", "backend", "-x", "signer", "-x", "*.md"]
    return lib.succeeds(*differ, release, lib.INSTALLED_DIR, stdout=subprocess.DEVNULL)


def take_release(version: int) -> Path:
    """Verify the site's release, delete the others, and return its folder."""
    text = f"release {version} doesn't download or verify"
    release = require("release", get_verified_release(version), text)
    lib.keep(f"{STATE_DIR}/releases/", release, release)
    text = (
        f"the site runs release {version}, older than release"
        f" {lib.INSTALLED_VERSION} here"
    )
    require("old-release", is_recent_enough(version, release), text)
    return release


def check_stall(commit: str) -> None:
    """Alert when the site's commit differs from ccs-back's for over LAG."""
    head = lib.output(*GIT, "rev-parse", "HEAD").strip()
    check(
        "stall",
        head != commit,
        "the site's commit has differed from ccs-back's for over an hour",
        hold=LAG,
    )


def check_site_commit(commit: str) -> None:
    """Require the site's commit in ccs-back's checkout."""
    is_commit = [*GIT, "cat-file", "-e", f"{commit}^{{commit}}"]
    found = lib.succeeds(*is_commit, stderr=subprocess.DEVNULL)
    text = f"the site's commit {commit} isn't in ccs-back's checkout"
    require("commit", found, text)
    check_stall(commit)


def read_snapshot(release: Path, status_json: bytes) -> bytes | None:
    """Restore the site's merge requests from status.json, and return their snapshot.

    Return None when status.json's merge requests are malformed or cannot be restored.
    """
    if not lib.accepts(snapshot.check_snapshot, status_json):
        return None
    try:
        status_py(release, "restore", STATUS, RUN_DIR / "in")
        return status_py(release, "mrs", RUN_DIR / "in")
    except lib.FAILED:
        return None


def is_recently_verified(snapshot_sum: str) -> bool:
    """Return whether GitLab confirmed this same set of merge requests within LAG."""
    verified = lib.read(STATE_DIR / "mrs-verified")
    verified_sum, _, verified_at = verified.rpartition(" ")
    # a damaged time counts as none, so GitLab is asked again
    fresh = verified_at.isdecimal() and 0 <= NOW - int(verified_at) < LAG
    return verified_sum == snapshot_sum and fresh


def verify_merge_requests(release: Path, site_mrs: bytes) -> str:
    """Return why the site's merge requests are unverified, or "" when GitLab's match."""
    snapshot_sum = lib.sha256(site_mrs)
    if is_recently_verified(snapshot_sum):
        return ""
    gitlab = RUN_DIR / "gitlab"
    (gitlab / "mr").mkdir(parents=True)
    try:
        lib.get_merge_requests(gitlab / "mr", STATE_DIR / "changes")
    except subprocess.CalledProcessError:
        return NO_GITLAB
    if status_py(release, "mrs", gitlab) != site_mrs:
        return MRS_DIFFER
    lib.write(STATE_DIR / "mrs-verified", f"{snapshot_sum} {NOW}")
    return ""


def check_merge_requests(release: Path, status_json: bytes) -> None:
    """Restore the site's merge requests, and compare them with GitLab's."""
    text = "status.json's merge requests are malformed or cannot be restored"
    site_mrs = require("snapshot", read_snapshot(release, status_json), text)
    try:
        text = verify_merge_requests(release, site_mrs)
    except lib.FAILED as error:
        lib.log_failed(error)
        text = "the site's merge requests can't be compared with GitLab's"
    # the web server can lag GitLab by an hour, so the alert waits 75 minutes
    check("merge-requests", bool(text), text, hold=4500)


def check_values() -> str:
    """Check the backend's latest values, build the render's, and return their hash.

    The web server builds them the same way. A site with other values fails the
    page compare, index.php/projects first.
    """
    verified, checked = RUN_DIR / "addresses", RUN_DIR / "checked"
    lib.verify_list(verified)
    accepted = lib.checked(values.checked, BACKEND_VALUES, "/dev/null", verified)
    check("values", accepted is None, "the backend's values are missing or refused")
    checked.write_text(accepted or "")
    return lib.render_values(checked, RUN_DIR / "in", verified)


def render_expected(release: Path, commit: str, inputs_hash: str) -> None:
    """Render the expected pages into EXPECTED_DIR, when the render's inputs changed."""
    rendered = STATE_DIR / "rendered"
    if inputs_hash == lib.read(rendered) and EXPECTED_DIR.is_dir():
        return
    # with rendered gone, a render cut short is redone next run
    shutil.rmtree(EXPECTED_DIR, ignore_errors=True)
    rendered.unlink(missing_ok=True)
    lib.export_tree(CHECKOUT, commit, RUN_DIR / "in")
    lib.render(release, RUN_DIR / "in", EXPECTED_DIR)
    lib.write(rendered, inputs_hash)


def pages_with(text: bytes) -> list[str]:
    """Return each proposal page of the expected render that holds text."""
    pages = sorted(glob.glob("proposals/*.html", root_dir=EXPECTED_DIR))
    return [page for page in pages if text in (EXPECTED_DIR / page).read_bytes()]


def check_addresses() -> None:
    """Alert when the address list does not verify.

    Also alert when a proposal that takes donations shows no address.
    """
    if not lib.has_data(RUN_DIR / "addresses"):
        text = "the address list doesn't verify, so no donation address shows"
        check("addresses", True, text)
        return
    missing = pages_with(b'class="no-address"')
    named = " ".join(missing[:10]) + (" and more" if missing[10:] else "")
    text = f"proposals take donations with no address on the list: {named}"
    check("addresses", bool(missing), text)


def check_render(release: Path, commit: str, status_json: bytes) -> None:
    """Render the site as it should be, and check it."""
    values_sum = check_values()
    status_sum = lib.sha256(status_json)
    inputs_hash = lib.sha256(f"{status_sum}\n{values_sum}\n".encode())
    render_expected(release, commit, inputs_hash)
    check_addresses()
    hosts = release / "deploy/site-hosts"
    allowed = lib.accepts(site.check_site, EXPECTED_DIR, RUN_DIR / "addresses", hosts)
    check("unlisted", not allowed, "the render shows an address or a link it may not")


def list_always() -> set[str]:
    """Return the files compared on every run."""
    always = set(ALWAYS)
    for path in (EXPECTED_DIR / "_astro").rglob("*.css"):
        always.add(str(path.relative_to(EXPECTED_DIR)))
    for qr in glob.glob("qr/*.png", root_dir=EXPECTED_DIR):
        always.add(qr)
        always.update(pages_with(os.fsencode(Path(qr).stem)))
    return always


def list_sample(files: list[str]) -> list[str]:
    """Return the next SAMPLE files, from where the last run stopped."""
    offset_file = STATE_DIR / "sample-offset"
    saved = lib.read(offset_file)
    # a damaged offset counts as none, so the sample starts over
    offset = int(saved) if saved.isdecimal() and int(saved) < len(files) else 0
    # saved first, so a page that crashes the run cannot stop the rotation
    lib.write(offset_file, str((offset + SAMPLE) % len(files)))
    return [files[(offset + i) % len(files)] for i in range(min(SAMPLE, len(files)))]


def page_check(path: str) -> str:
    """Return the name of the check that compares the file at path."""
    return f"page-{lib.sha256(path.encode())[:16]}"


def list_failing(listed: set[str]) -> list[str]:
    """Return each failing page still listed, so it is compared again until it passes."""
    checks = {page_check(path): path for path in listed}
    failing = ALERTS.names("page-")
    for name in failing:
        if name not in checks:
            check(name, False, "")
    return [checks[name] for name in failing if name in checks]


def is_same(fetched: Path, expected: Path) -> bool:
    """Return whether both files hold the same bytes, and False when one is missing."""
    try:
        return fetched.read_bytes() == expected.read_bytes()
    except OSError:
        return False


def compare_page(path: str, circuit: str) -> None:
    """Fetch one file from the live site, and check it against the expected render.

    The two must match byte for byte.
    """
    page = RUN_DIR / "page"
    # visitors ask for a folder, which the web server answers with its index.html
    asked = path.removesuffix("index.html") if Path(path).name == "index.html" else path
    url = f"{lib.SITE}/{urllib.parse.quote(asked)}"
    fetched = fetch_url(url, page, circuit, *BROWSER)
    same = fetched and is_same(page, EXPECTED_DIR / path)
    check(page_check(path), not same, f"page {path} differs from the expected render")


def compare_pages(circuit: str) -> None:
    """Compare the files always compared, SAMPLE more in turn, and each failing page."""
    files = sorted(
        str(path.relative_to(EXPECTED_DIR))
        for path in EXPECTED_DIR.rglob("*")
        if path.is_file()
    )
    always = list_always()
    sample = list_sample(files)
    again = list_failing(always.union(files))
    for path in sorted({*always, *sample, *again}):
        compare_page(path, circuit)


def monitor() -> None:
    """Run each check in order; a failing check the later ones need ends the run."""
    shutil.rmtree(RUN_DIR, ignore_errors=True)
    # the render's inputs, which the checks below write in turn
    (RUN_DIR / "in").mkdir(parents=True)
    (STATE_DIR / "releases").mkdir(exist_ok=True)
    check_keys()
    # two new circuits, so the web server cannot tie the pages to the request
    # for status.json, which marks the monitor
    status_circuit, page_circuit = secrets.token_hex(8), secrets.token_hex(8)
    version, commit, status_json = read_status(status_circuit)
    release = take_release(version)
    check_site_commit(commit)
    check_merge_requests(release, status_json)
    check_render(release, commit, status_json)
    compare_pages(page_circuit)


def send_heartbeat() -> None:
    """Request the heartbeat URL, when there is one.

    A heartbeat service sees the monitor or Tor stop, which no alert can show.
    """
    if lib.credential("heartbeat_url") and not lib.request_url("heartbeat_url"):
        lib.log("heartbeat not sent")


def main() -> None:
    # ccs-back's checkout belongs to another user, so git is told to trust it
    os.environ.update(
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="safe.directory",
        GIT_CONFIG_VALUE_0=str(CHECKOUT),
    )
    crashed = True
    try:
        with contextlib.suppress(Ended):
            monitor()
        crashed = False
    finally:
        check("monitor", crashed, "the monitor crashed or timed out")
        sent = ALERTS.send()
    if sent:
        send_heartbeat()
    shutil.rmtree(RUN_DIR)


if __name__ == "__main__":
    lib.main(main)
