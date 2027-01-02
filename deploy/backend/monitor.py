#!/usr/bin/python3 -I
"""Check the live site against its sources and a render of its release.

Exit: 0 when the run ends, whatever it found, and 1 when it crashes or times out; it
reports through alerts.
"""

import calendar
import contextlib
import glob
import json
import os
import secrets
import shutil
import subprocess
import time
import traceback
import urllib.parse
from pathlib import Path

# the physical path, so a run that overlaps an install stays in one release
MODULES = Path(__file__).resolve().parents[1] / "shared/modules.py"
exec(compile(MODULES.read_bytes(), MODULES, "exec"), {"__file__": str(MODULES)})
from checks import address_list, expiry, site, snapshot, values
from checks.addresses import unlisted
from checks.common import Reject, read_capped
from render import runner
from render.inputs import read_merge_requests, read_wallets
from shared import config, history, lib, merge_requests
from shared.alerts import Alerts, credential, request_url

STATE_DIR = Path(os.environ["STATE_DIRECTORY"])
RUN_DIR = STATE_DIR / "run"
STATUS = RUN_DIR / "status.json"
EXPECTED_DIR = STATE_DIR / "expected"
CHECKOUT = Path(os.environ["CCS_BACK"], "proposals")
BACKEND_VALUES = Path("/var/lib/ccs-backend/values")
# what Tor Browser asks for a page; keep it to each Tor Browser major release
BROWSER_AGENT = "Mozilla/5.0 (Windows NT 10.0; rv:153.0) Gecko/20100101 Firefox/153.0"
BROWSER = ["--compressed", "-A", BROWSER_AGENT]
for header in [
    "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language: en-US,en;q=0.5",
    "Accept-Encoding: gzip, deflate, br, zstd",
    "Upgrade-Insecure-Requests: 1",
    "Sec-Fetch-Dest: document",
    "Sec-Fetch-Mode: navigate",
    "Sec-Fetch-Site: none",
    "Sec-Fetch-User: ?1",
    "Priority: u=0, i",
]:
    BROWSER += ["-H", header]
# each header nginx may send; any other, such as Location or Refresh, could take a
# visitor elsewhere
HEADERS = set(
    "accept-ranges cache-control connection content-encoding content-length"
    " content-security-policy content-type date etag expires last-modified"
    " referrer-policy server strict-transport-security transfer-encoding"
    " x-content-type-options".split()
)
DOWNLOAD = "--disable -fsS --max-time 60 --max-filesize 10000000".split()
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
SAMPLE = 10
LAG = 3600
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


def check_machine() -> None:
    """Alert on a signing key that expires soon, and on a restart that is due.

    It runs first, as it does not depend on the site.
    """
    text, expiring = "", False
    try:
        expiry.expiring([str(config.RELEASE_SIGNERS), str(config.ADDRESS_SIGNERS)])
    except Reject as reason:
        text, expiring = str(reason), True
    # a check that crashes alerts too
    except Exception:
        traceback.print_exc()
        text, expiring = "the check of the signing keys crashed", True
    check("key-expiry", expiring, text)
    ALERTS.check_restart("backend")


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
        # a date that cannot be read counts as expired, so it alerts
        expiry, day = 0, "an unknown day"
    expiring = expiry <= NOW + 14 * 86400
    check("cert-expiry", expiring, f"the site's certificate expires on {day}")


def read_status(circuit: str) -> tuple[int, str, bytes]:
    """Return the release and commit that the site's status.json names, and the file.

    The web server is not trusted, so checks/snapshot.py checks both fields.
    """
    with open(RUN_DIR / "certs", "w") as certs:
        url = f"{config.SITE}/status.json"
        fetched = fetch_url(url, STATUS, circuit, "-w", "%{certs}", stdout=certs)
    data = b""
    names: tuple[int, str] | None = None
    if fetched:
        check_certificate()
        data = lib.checked(read_capped, STATUS, snapshot.STATUS_CAP, "status")
    if data:
        names = lib.checked(snapshot.check_status, data)
    text = "status.json is malformed" if fetched else "the site doesn't answer"
    release, commit = require("status", names, text)
    return release, commit, data


def check_stall(commit: str) -> None:
    """Alert when the site's commit differs from ccs-back's for over LAG."""
    head = lib.output(*GIT, "rev-parse", "HEAD").strip()
    text = "the site's commit has differed from ccs-back's for over an hour"
    check("stall", head != commit, text, hold=LAG)


def check_site_commit(commit: str) -> None:
    """Require the site's commit on the branch that ccs-back has checked out."""
    merged = [*GIT, "merge-base", "--is-ancestor", commit, "HEAD"]
    found = lib.succeeds(*merged, stderr=subprocess.DEVNULL)
    text = f"the site's commit {commit} isn't in ccs-back's checkout"
    require("commit", found, text)
    check_stall(commit)


def read_mrs(folder: Path) -> bytes:
    """Return the merge requests as the render reads them, but without their votes.

    Votes change between fetches.
    """
    mrs = read_merge_requests(folder)
    for mr in mrs:
        del mr["upvotes"], mr["downvotes"]
    return json.dumps(mrs).encode()


def is_recently_verified(snapshot_sum: str) -> bool:
    """Return whether GitLab confirmed this same set of merge requests within LAG."""
    verified = lib.read(STATE_DIR / "mrs-verified")
    verified_sum, _, verified_at = verified.rpartition(" ")
    fresh = verified_at.isdecimal() and 0 <= NOW - int(verified_at) < LAG
    return verified_sum == snapshot_sum and fresh


def verify_merge_requests() -> str:
    """Return why the site's merge requests are unverified, or "" when GitLab's match."""
    site_mrs = read_mrs(RUN_DIR / "in/mr")
    snapshot_sum = lib.sha256(site_mrs)
    if is_recently_verified(snapshot_sum):
        return ""
    gitlab = RUN_DIR / "gitlab"
    gitlab.mkdir()
    try:
        merge_requests.fetch(config.GITLAB_API, gitlab, STATE_DIR / "changes")
    except lib.Stop as error:
        lib.log(str(error))
        return NO_GITLAB
    if read_mrs(gitlab) != site_mrs:
        return MRS_DIFFER
    lib.write(STATE_DIR / "mrs-verified", f"{snapshot_sum} {NOW}")
    return ""


def check_merge_requests(status_json: bytes) -> None:
    """Give the render the site's merge requests, and compare them with GitLab's."""
    checked = lib.checked(snapshot.check_snapshot, status_json)
    text = "status.json's merge requests are malformed"
    merge_requests: list[dict] = require("snapshot", checked, text)
    lib.write(RUN_DIR / "in/mr/open.json", json.dumps(merge_requests))
    try:
        text = verify_merge_requests()
    # escaped, as it may quote anyone's merge request
    except Exception as error:
        lib.log(ascii(error))
        text = "the site's merge requests can't be compared with GitLab's"
    # the web server can lag GitLab by an hour, so the alert waits 75 minutes
    check("merge-requests", bool(text), text, hold=4500)


def check_values() -> str:
    """Check the backend's latest values, build the render's, and return their hash.

    The web server builds them the same way. A site with other values fails the
    page compare, index.php/projects first.
    """
    verified, checked = RUN_DIR / "addresses", RUN_DIR / "checked"
    runner.verify_list(verified)
    accepted = lib.checked(values.checked, BACKEND_VALUES, "/dev/null", verified)
    check("values", accepted is None, "the backend's values are missing or refused")
    checked.write_text(accepted or "")
    return runner.write_values(checked, RUN_DIR / "in", verified)


def render_expected(commit: str, inputs_hash: str) -> None:
    """Render the expected pages into EXPECTED_DIR, when the render's inputs changed."""
    rendered = STATE_DIR / "rendered"
    if inputs_hash == lib.read(rendered) and EXPECTED_DIR.is_dir():
        return
    # with rendered gone, a render cut short is redone next run
    shutil.rmtree(EXPECTED_DIR, ignore_errors=True)
    rendered.unlink(missing_ok=True)
    history.export_tree(CHECKOUT, commit, RUN_DIR / "in")
    runner.render(config.INSTALLED_DIR, RUN_DIR / "in", EXPECTED_DIR)
    lib.write(rendered, inputs_hash)


def pages_with(text: bytes) -> list[str]:
    """Return each proposal page of the expected render that holds text."""
    pages = sorted(glob.glob("proposals/*.html", root_dir=EXPECTED_DIR))
    return [page for page in pages if text in (EXPECTED_DIR / page).read_bytes()]


def check_addresses() -> None:
    """Alert when the address list does not verify, or has 5% or less left unused.

    Also alert when a proposal that takes donations shows no address.
    """
    text = "the address list doesn't verify, so no donation address shows"
    check("address-list", not lib.has_data(RUN_DIR / "addresses"), text)
    missing = pages_with(b'class="no-address"')
    named = " ".join(missing[:10]) + (" and more" if missing[10:] else "")
    text = f"proposals take donations with no address on the list: {named}"
    check("addresses", bool(missing), text)
    listed = address_list.for_proposals(str(RUN_DIR / "addresses"))
    shown = {w.address for w in read_wallets(RUN_DIR / "in/values").values()}
    left = len(listed - shown)
    text = f"unused addresses left on the address list: {left} of {len(listed)}"
    check("list-end", bool(listed) and 20 * left <= len(listed), text)


def check_render(commit: str, status_json: bytes) -> None:
    """Render the site as it should be, and check it."""
    values_sum = check_values()
    status_sum = lib.sha256(status_json)
    inputs_hash = lib.sha256(f"{status_sum}\n{values_sum}\n".encode())
    render_expected(commit, inputs_hash)
    check_addresses()
    allowed = lib.accepts(site.check_site, EXPECTED_DIR, RUN_DIR / "in")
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
    offset = int(saved) if saved.isdecimal() and int(saved) < len(files) else 0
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
        # the render of another commit can lack a failing page
        if name not in checks and not ALERTS.names("stall"):
            check(name, False, "")
    return [checks[name] for name in failing if name in checks]


def is_same(fetched: Path, expected: Path) -> bool:
    """Return whether both files hold the same bytes, and False when one is missing."""
    try:
        return fetched.read_bytes() == expected.read_bytes()
    except OSError:
        return False


def shows_unlisted(page: Path) -> bool:
    """Return whether a page shows an address that the list lacks.

    Without a list, none can be judged.
    """
    rows = address_list.read(str(RUN_DIR / "addresses"))
    listed = {row["address"] for row in rows}
    # a replaced byte would take ten times the memory of a character
    text = page.read_bytes().decode(errors="ignore")
    return bool(listed) and any(unlisted(text, listed))


def compare_page(path: str, circuit: str) -> bool:
    """Fetch one file from the live site, and check it against the expected render.

    The two must match byte for byte, under no header but nginx's. Return whether the
    file shows an address that the list lacks.
    """
    page, headers = RUN_DIR / "page", RUN_DIR / "headers"
    asked = path.removesuffix("index.html") if Path(path).name == "index.html" else path
    url = f"{config.SITE}/{urllib.parse.quote(asked)}"
    fetched = fetch_url(url, page, circuit, *BROWSER, "-D", str(headers))
    sent = {row.split(":")[0].lower() for row in lib.read(headers).splitlines()[1:]}
    same = fetched and sent <= HEADERS and is_same(page, EXPECTED_DIR / path)
    text = f"page {path} differs from the expected render"
    # a donation can change the site during a run, or during two in a row
    check(page_check(path), not same, text, hold=1800)
    return fetched and not same and shows_unlisted(page)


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
    pages = sorted({*always, *sample, *again})
    wrong = " ".join([path for path in pages if compare_page(path, circuit)][:10])
    text = f"donors can lose money: an address that is not on the list shows on {wrong}"
    check("wrong-address", bool(wrong), text, hold=0)


def monitor() -> None:
    """Run each check in order; a failing check the later ones need ends the run."""
    shutil.rmtree(RUN_DIR, ignore_errors=True)
    (RUN_DIR / "in/mr").mkdir(parents=True)
    check_machine()
    # two new circuits, so the web server cannot tie the pages to the request
    # for status.json, which marks the monitor
    status_circuit, page_circuit = secrets.token_hex(8), secrets.token_hex(8)
    version, commit, status_json = read_status(status_circuit)
    text = f"the site runs release {version}, not {config.INSTALLED_VERSION} as here"
    require("release", str(version) == config.INSTALLED_VERSION, text)
    check_site_commit(commit)
    check_merge_requests(status_json)
    check_render(commit, status_json)
    compare_pages(page_circuit)


def send_heartbeat() -> None:
    """Request the heartbeat URL, when there is one.

    A heartbeat service sees the monitor or Tor stop, which no alert can show.
    """
    if credential("heartbeat_url") and not request_url("heartbeat_url"):
        lib.log("heartbeat not sent")


def main() -> None:
    # ccs-back's checkout belongs to another user, so git is told to trust it
    os.environ.update(
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="safe.directory",
        GIT_CONFIG_VALUE_0=str(CHECKOUT),
    )
    finished = False
    try:
        with contextlib.suppress(Ended):
            monitor()
            finished = True
    finally:
        # also after Ended, or a site could fail another check each run and never alert
        check("monitor", not finished, "the monitor stopped before its last check")
        sent = ALERTS.send()
    if sent:
        send_heartbeat()
    shutil.rmtree(RUN_DIR)


if __name__ == "__main__":
    lib.main(main)
