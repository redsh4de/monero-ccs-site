"""monitor.py: the backend's checks of the live site."""

import shutil
import time

import pytest

from fetching import git
from monitoring import ALWAYS, VALUES, Monitored, SiteServer, certificate, page
from harness import EXAMPLE, replaced, stand_in
from signing import (
    ADDRESS_KEYRING,
    ADDRESS_LIST,
    RELEASE_KEYRING,
    RELEASE_SIGNERS,
    publish,
)
from web import DIST, B, C


@pytest.fixture(scope="module")
def baseline(tmp_path_factory, keys):
    """Return a site the monitor has checked once, which every test copies."""
    root = tmp_path_factory.mktemp("baseline")
    site = SiteServer(certificate(root / "site.pem", 365))
    yield Monitored.build(root, keys, site)
    site.stop()


@pytest.fixture
def monitored(baseline, tmp_path, server) -> Monitored:
    return baseline.copy(tmp_path / "monitored", server)


def test_a_matching_site_raises_no_alert(monitored):
    monitored.monitor()
    assert monitored.failures() == []
    assert monitored.server.alerts() == []


def differs(path: str) -> str:
    """Return the alert for a page that differs from the expected render."""
    return f"ccs monitor: page {path} differs from the expected render ({page(path)})"


def assert_alerts_after_ten_minutes(monitored, path: str) -> None:
    monitored.monitor()
    monitored.age(page(path), 500)
    monitored.monitor()
    assert monitored.server.alerts() == []
    monitored.age(page(path), 700)
    monitored.monitor()
    assert monitored.server.alerts() == [differs(path)]


def test_a_changed_page_alerts_after_ten_minutes_and_resolves_when_fixed(monitored):
    path = "proposals/example-funding.html"
    monitored.flip(path)
    monitored.monitor()
    assert monitored.server.alerts() == []
    monitored.age(page(path), 700)
    monitored.monitor()
    assert monitored.server.alerts() == [differs(path)]
    monitored.flip(path)
    monitored.monitor()
    assert monitored.server.alerts() == [differs(path), f"resolved: {differs(path)}"]


def test_a_failing_page_reminds_once_a_day(monitored):
    monitored.flip("index.html")
    assert_alerts_after_ten_minutes(monitored, "index.html")
    monitored.age(page("index.html"), 80000, field=1)
    monitored.monitor()
    assert monitored.server.alerts() == [differs("index.html")]
    monitored.age(page("index.html"), 90000, field=1)
    monitored.monitor()
    assert monitored.server.alerts() == [differs("index.html")] * 2


def test_a_host_that_only_the_sites_newer_release_lists_is_no_failure(monitored):
    (monitored.release(1) / "deploy/site-hosts").write_text("")
    monitored.monitor()
    assert "unlisted" not in monitored.failures()


def test_a_changed_stylesheet_alerts(monitored):
    path = next(path for path in monitored.expected() if path.endswith(".css"))
    monitored.flip(path)
    monitored.monitor()
    assert monitored.failures() == [page(path)]


def test_a_changed_qr_code_alerts(monitored):
    qr = next(path for path in monitored.expected() if path.startswith("qr/"))
    monitored.flip(qr)
    assert_alerts_after_ten_minutes(monitored, qr)


def test_the_fixed_always_checked_pages_alert_in_one_message(monitored):
    for path in ALWAYS:
        monitored.flip(path)
    monitored.monitor()
    for path in ALWAYS:
        monitored.age(page(path), 700)
    monitored.monitor()
    posts = [sorted(post.split("|")) for post in monitored.server.alerts()]
    assert posts == [sorted(differs(path) for path in ALWAYS)]


def test_every_page_with_a_template_of_its_own_is_always_checked():
    templates = {path.stem for path in (DIST / "templates").glob("*.html")}
    pages = {f"{name}/index.html" for name in templates - {"home", "proposal"}}
    assert pages and pages <= set(ALWAYS)


def test_a_file_whose_name_needs_quoting_in_a_url_is_compared(monitored):
    name = "a b#c.txt"
    for root in (monitored.site, monitored.state / "expected"):
        (root / name).write_text("x")
    offset = monitored.expected().index(name)
    (monitored.state / "sample-offset").write_text(f"{offset}\n")
    monitored.monitor()
    assert name in monitored.site_server.requested
    assert monitored.failures() == []


TOR_BROWSER_16 = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; rv:153.0) Gecko/20100101 Firefox/153.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}


def test_each_page_is_asked_for_as_tor_browser_asks(monitored, tmp_path):
    """A curl config file adds nothing to the requests."""
    (tmp_path / ".curlrc").write_text('header = "X-Curlrc: 1"\n')
    monitored.monitor(CURL_HOME=str(tmp_path))
    for path in ALWAYS:
        headers = monitored.site_server.headers[path]
        assert {name: headers[name] for name in TOR_BROWSER_16} == TOR_BROWSER_16
        assert "X-Curlrc" not in headers
        assert "gzip" in headers["Accept-Encoding"]


def test_each_run_asks_for_status_json_and_the_pages_on_two_new_circuits(
    monitored, tmp_path
):
    """Each request to the site is bounded in time and size, too."""
    log = tmp_path / "curl.log"
    curl = f'#!/bin/sh\nprintf "%s\\n" "$@" @@ >>{log}\nexec /usr/bin/curl "$@"\n'
    path = stand_in(tmp_path / "bin", "curl", curl)

    def circuits() -> tuple[set[str], set[str]]:
        """Return the proxy users of the last run's site requests: status.json's, pages'."""
        status, pages = set(), set()
        for call in log.read_text().split("@@\n")[:-1]:
            args = call.splitlines()
            if args[-1].startswith(monitored.site_server.url):
                bounds = [
                    args[args.index(f) + 1] for f in ("--max-time", "--max-filesize")
                ]
                assert bounds == ["60", "200000000"]
                # a folder's index.html is asked for at the folder, as visitors ask
                assert not args[-1].endswith("index.html")
                user = args[args.index("--proxy-user") + 1]
                (status if args[-1].endswith("/status.json") else pages).add(user)
        log.unlink()
        return status, pages

    monitored.monitor(PATH=path)
    status, pages = circuits()
    assert len(status) == len(pages) == 1 and status != pages
    monitored.monitor(PATH=path)
    assert circuits()[0].isdisjoint(status | pages)


def test_a_run_deletes_the_releases_the_site_no_longer_runs(monitored):
    (monitored.state / "releases/7").mkdir()
    monitored.monitor()
    assert sorted(p.name for p in (monitored.state / "releases").iterdir()) == ["1"]


def test_values_unlike_the_backends_show_in_the_projects_page(monitored):
    VALUES.write_text(replaced(VALUES.read_text(), "raised=10 ", "raised=11 "))
    monitored.monitor()
    assert page("index.php/projects") in monitored.failures()


def test_a_vote_count_the_ideas_page_does_not_show_is_found(monitored):
    monitored.edit_merge_requests(lambda mrs: mrs[-1].update(upvotes=99))
    monitored.monitor()
    assert page("ideas/index.html") in monitored.failures()


def test_a_failing_sampled_page_is_compared_again_after_the_sample_moves_on(monitored):
    path, files = "how-to-ccs/index.html", monitored.expected()
    (monitored.state / "sample-offset").write_text(f"{files.index(path)}\n")
    monitored.flip(path)
    assert_alerts_after_ten_minutes(monitored, path)


def test_an_always_checked_page_missing_from_the_render_alerts(monitored):
    path = "donate/index.html"
    (monitored.state / "expected" / path).unlink()
    assert_alerts_after_ten_minutes(monitored, path)
    (monitored.state / "rendered").unlink()
    monitored.monitor()
    assert monitored.failures() == []


def test_a_failing_page_that_left_the_site_resolves(monitored):
    name = "page-ffffffffffffffff"
    text = "ccs monitor: page gone/away.html differs from the expected render"
    (monitored.alerts / name).write_text(f"{int(time.time())} 1 {text}\n")
    monitored.monitor()
    assert monitored.server.alerts() == [f"resolved: {text} ({name})"]


def test_a_page_the_site_redirects_alerts_though_its_target_matches(monitored):
    feed = monitored.site / "feed.xml"
    data = feed.read_bytes()
    feed.unlink()
    feed.mkdir()
    (feed / "index.html").write_bytes(data)
    monitored.monitor()
    assert monitored.failures() == [page("feed.xml")]


def test_every_file_is_compared_within_the_sample_rotation(monitored):
    files = monitored.expected()
    assert len(files) > 10
    (monitored.state / "sample-offset").write_text("0\n")
    monitored.monitor()
    assert (monitored.state / "sample-offset").read_text() == "10\n"
    for _ in range(10, len(files), 10):
        monitored.monitor()
    assert sorted(set(files) - set(monitored.site_server.requested)) == []


def test_a_render_cut_short_is_redone_though_its_inputs_change_back(monitored):
    templates = monitored.state / "releases/1/dist/templates"
    aside = templates.rename(templates.with_name("aside"))
    values = VALUES.read_text()
    VALUES.write_text(replaced(values, "raised=10 ", "raised=11 "))
    monitored.monitor(refusal="the render failed")
    aside.rename(templates)
    VALUES.write_text(values)
    monitored.monitor()
    assert monitored.failures() == []


def test_unchanged_inputs_cause_no_render(monitored):
    (monitored.state / "expected/index.html").unlink()
    monitored.monitor()
    assert not (monitored.state / "expected/index.html").exists()


MRS_DIFFER = "ccs monitor: the site's merge requests differ from GitLab's"


def test_merge_requests_unlike_gitlabs_alert_only_after_75_minutes(monitored):
    monitored.edit_merge_requests(lambda mrs: mrs[0].update(title="Not on GitLab"))
    monitored.failing_for("merge-requests", 4480)
    monitored.monitor()
    assert monitored.server.alerts() == []
    monitored.age("merge-requests", 4520)
    monitored.monitor()
    assert monitored.server.alerts() == [f"{MRS_DIFFER} (merge-requests)"]


def test_a_missing_open_merge_request_fails_the_check(monitored):
    monitored.edit_merge_requests(lambda mrs: mrs.pop(0))
    monitored.monitor()
    assert monitored.reason("merge-requests") == MRS_DIFFER


def test_gitlab_not_answering_leaves_the_merge_requests_unverified(monitored):
    monitored.forget_verification()
    monitored.server.fail()
    monitored.failing_for("merge-requests", 5000)
    monitored.monitor()
    assert monitored.server.alerts() == [
        "ccs monitor: GitLab's merge request API doesn't answer, so the site's"
        " merge requests are unverified (merge-requests)"
    ]


def test_a_gitlab_that_stalls_leaves_the_merge_requests_unverified(monitored, tmp_path):
    """A stand-in cuts mrs.py's limit to 1 s, and GitLab's list never comes."""
    bin_dir = tmp_path / "bin"
    short = 'case "$2" in */mrs.py) shift; exec /usr/bin/timeout 1 "$@" ;; esac\n'
    stand_in(bin_dir, "timeout", f'#!/bin/sh\n{short}exec /usr/bin/timeout "$@"\n')
    stalls = 'case "$*" in */api/graphql*) sleep 600 ;; esac\nexec /usr/bin/curl "$@"\n'
    path = stand_in(bin_dir, "curl", f"#!/bin/sh\n{stalls}")
    monitored.forget_verification()
    monitored.monitor(PATH=path)
    assert monitored.reason("merge-requests") == (
        "ccs monitor: GitLab's merge request API doesn't answer, so the site's"
        " merge requests are unverified"
    )


def test_a_verified_set_is_asked_about_again_only_an_hour_on(monitored):
    monitored.server.set_merge_requests([])
    monitored.forget_verification(age=3000)
    monitored.monitor()
    assert monitored.server.calls("/api/graphql") == 0
    monitored.forget_verification()
    monitored.monitor()
    assert monitored.reason("merge-requests") == MRS_DIFFER


def test_a_verification_dated_in_the_future_is_asked_about_again(monitored):
    """A clock that jumped back must not skip GitLab for as long as the jump."""
    monitored.server.set_merge_requests([])
    monitored.forget_verification(age=-86400)
    monitored.monitor()
    assert monitored.reason("merge-requests") == MRS_DIFFER


def test_a_status_py_failing_on_gitlabs_merge_requests_alerts_so_and_logs_why(
    monitored,
):
    script = monitored.state / "releases/1/deploy/render/status.py"
    fail = 'import sys\nif sys.argv[-1].endswith("gitlab"):\n    sys.exit("\\x1b")\n'
    script.write_text(fail + script.read_text())
    monitored.forget_verification()
    assert "\\x1b" in monitored.monitor().stderr
    text = "ccs monitor: the site's merge requests can't be compared with GitLab's"
    assert monitored.reason("merge-requests") == text


def test_votes_cast_since_the_sites_fetch_are_no_mismatch(monitored):
    path = monitored.server.state / "mrs.json"
    path.write_text(replaced(path.read_text(), '"upvotes": 7,', '"upvotes": 12,'))
    monitored.forget_verification()
    monitored.monitor()
    assert monitored.failures() == []
    assert monitored.server.calls("/api/graphql") > 0


@pytest.mark.parametrize(
    "edit, reason",
    [
        (lambda mrs: mrs[0].clear(), "snapshot: a merge request has other fields"),
        (lambda mrs: mrs[0].update(upvotes="7"), "snapshot: a vote count is malformed"),
        (
            lambda mrs: mrs[0].update(adds=["a.md", "b.md"]),
            "snapshot: a merge request's files are malformed",
        ),
    ],
)
def test_malformed_merge_requests_in_status_json_are_refused_not_a_crash(
    monitored, edit, reason
):
    monitored.edit_merge_requests(edit)
    assert reason in monitored.monitor().stderr
    assert monitored.failures() == ["snapshot"]


def test_backend_values_the_check_refuses_alert_as_values(monitored):
    VALUES.write_text("not values\n")
    monitored.monitor()
    text = "ccs monitor: the backend's values are missing or refused"
    assert monitored.reason("values") == text


def test_an_address_list_that_does_not_verify_alerts(monitored):
    ADDRESS_LIST.write_text("an unsigned line\n")
    monitored.failing_for("addresses", 700)
    monitored.monitor()
    assert monitored.server.alerts() == [
        "ccs monitor: the address list doesn't verify, so no donation address"
        " shows (addresses)"
    ]


def test_a_proposal_whose_address_is_not_listed_alerts_naming_it(monitored):
    VALUES.write_text(replaced(VALUES.read_text(), f"address={B}\n", f"address={C}\n"))
    monitored.failing_for("addresses", 700)
    monitored.monitor()
    assert monitored.server.alerts() == [
        "ccs monitor: proposals take donations with no address on the list:"
        " proposals/example-no-address.html (addresses)"
    ]


def test_the_addresses_alert_names_ten_proposals_at_most(monitored):
    pages = [f"proposals/p{i:02}.html" for i in range(11)]
    for path in pages:
        (monitored.state / "expected" / path).write_text('<p class="no-address">')
    monitored.monitor()
    text = "proposals take donations with no address on the list"
    named = " ".join(pages[:10])
    assert monitored.reason("addresses") == f"ccs monitor: {text}: {named} and more"


def test_an_expected_render_gone_missing_is_redone(monitored):
    shutil.rmtree(monitored.state / "expected")
    monitored.monitor()
    assert monitored.failures() == []


def test_a_run_cut_short_leaves_nothing_the_next_run_trips_on(monitored):
    (monitored.state / "run/download").mkdir(parents=True)
    monitored.monitor()
    assert monitored.failures() == []


def test_a_render_that_shows_an_unlisted_address_alerts(monitored):
    index = monitored.state / "expected/index.html"
    index.write_text(replaced(index.read_text(), "</body>", f"<p>{C}</p></body>"))
    monitored.failing_for("unlisted", 700)
    monitored.monitor()
    assert monitored.server.alerts() == [
        "ccs monitor: the render shows an address or a link it may not (unlisted)"
    ]


@pytest.mark.parametrize(
    "keyring, signers",
    [(ADDRESS_KEYRING, ["addresser"]), (RELEASE_KEYRING, RELEASE_SIGNERS)],
)
def test_a_signing_key_that_expires_soon_alerts_naming_it_and_its_day(
    monitored, keys, keyring, signers
):
    name = f"{keyring.stem}-soon"
    keys.gpg("--quick-gen-key", name, "ed25519", "sign", "10d")
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 10 * 86400))
    keys.keyring(keyring, *signers, name)
    monitored.failing_for("key-expiry", 700)
    monitored.monitor()
    assert monitored.server.alerts() == [
        f"ccs monitor: keys expire: {name}: {day} (key-expiry)"
    ]


def test_a_key_check_that_crashes_alerts_so_and_logs_its_traceback(monitored, tmp_path):
    gpg = '#!/bin/sh\ncase "$*" in *--show-keys*) printf "\\377"; exit;; esac\n'
    path = stand_in(tmp_path / "bin", "gpg", gpg + 'exec /usr/bin/gpg "$@"\n')
    assert "UnicodeDecodeError" in monitored.monitor(PATH=path).stderr
    text = "ccs monitor: the check of the signing keys crashed"
    assert monitored.reason("key-expiry") == text


@pytest.mark.parametrize(
    "path, damaged",
    [
        ("run/alerts/status", lambda text: "x y z"),
        ("state/sample-offset", lambda text: "x"),
        ("state/mrs-verified", lambda text: text.split()[0] + " x"),
    ],
)
def test_a_damaged_state_file_counts_as_none(monitored, path, damaged):
    file = monitored.root / path
    file.write_text(damaged(file.read_text() if file.exists() else "") + "\n")
    monitored.monitor()
    assert monitored.failures() == []


def test_a_site_certificate_that_expires_within_14_days_alerts_naming_its_day(
    monitored, tmp_path
):
    pem = certificate(tmp_path / "site.pem", 14)
    # the rest of the chain outlives it, as an intermediate certificate does
    pem.write_text(pem.read_text() + certificate(tmp_path / "ca.pem", 365).read_text())
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 14 * 86400))
    monitor_at(monitored, SiteServer(pem), CURL_CA_BUNDLE=str(pem))
    text = f"ccs monitor: the site's certificate expires on {day}"
    assert monitored.reason("cert-expiry") == text


def test_a_site_certificate_valid_for_over_14_days_does_not_alert(monitored, tmp_path):
    pem = certificate(tmp_path / "site.pem", 15)
    monitor_at(monitored, SiteServer(pem), CURL_CA_BUNDLE=str(pem))
    assert "cert-expiry" not in monitored.failures()


def test_a_site_certificate_whose_date_curl_does_not_give_alerts(monitored):
    """Over plain HTTP, curl gives no certificate, as when it can't read one."""
    monitor_at(monitored, SiteServer())
    text = "ccs monitor: the site's certificate expires on an unknown day"
    assert monitored.reason("cert-expiry") == text


def monitor_at(monitored, site: SiteServer, **env: str) -> None:
    """Run the monitor on the site at a new URL, so feed.xml differs."""
    site.serve(monitored.site)
    try:
        monitored.monitor(SITE=site.url, **env)
    finally:
        site.stop()


def test_a_status_json_that_is_not_json_alerts(monitored):
    (monitored.site / "status.json").write_text("nope")
    assert "status: not JSON" in monitored.monitor().stderr
    assert monitored.failures() == ["status"]


@pytest.mark.parametrize(
    "damage, logged",
    [("flip", "release: "), ("unpublish", "monitor.py: can't download")],
    ids=["tampered", "missing"],
)
def test_a_release_that_does_not_download_or_verify_alerts_and_logs_why(
    monitored, keys, damage, logged
):
    tar = publish(monitored.root / "releases", 2, keys)
    if damage == "flip":
        data = bytearray(tar.read_bytes())
        data[len(data) // 2] ^= 1
        tar.write_bytes(data)
    else:
        tar.unlink()
    monitored.set_status(release=2)
    assert logged in monitored.monitor().stderr
    assert monitored.failures() == ["release"]


def test_a_site_commit_missing_from_ccs_backs_checkout_alerts(monitored):
    monitored.set_status(commit="f" * 40)
    monitored.monitor()
    assert monitored.failures() == ["commit"]


@pytest.mark.parametrize("over, failures", [(0, []), (1, ["status"])])
def test_status_json_is_read_up_to_10_mb(monitored, over, failures):
    path = monitored.site / "status.json"
    path.write_text(path.read_text().ljust(10_000_000 + over))
    monitored.monitor()
    assert monitored.failures() == failures


def test_a_page_missing_from_the_site_alerts_with_curls_reason(monitored):
    (monitored.site / "feed.xml").unlink()
    assert "curl: (22)" in monitored.monitor().stderr
    assert monitored.failures() == [page("feed.xml")]


def test_a_site_that_does_not_answer_is_recorded_with_curls_reason(monitored):
    assert "curl: (7)" in monitored.monitor(SITE="http://127.0.0.1:1").stderr
    assert monitored.failures() == ["status"]


def test_a_site_over_an_hour_behind_ccs_back_alerts(monitored):
    """The expected render stays the site's commit's, so only the stall fails."""
    trust = ("-c", "safe.directory=*")
    shutil.copy(EXAMPLE / "proposals/example-funding.md", monitored.checkout / "b.md")
    git(monitored.checkout, *trust, "add", "b.md")
    git(monitored.checkout, *trust, "commit", "-q", "-m", "newer")
    (monitored.state / "rendered").unlink()
    monitored.monitor()
    assert monitored.failures() == ["stall"]
    monitored.age("stall", 3580)
    monitored.monitor()
    assert monitored.server.alerts() == []
    monitored.age("stall", 3620)
    monitored.monitor()
    assert monitored.server.alerts() == [
        "ccs monitor: the site's commit has differed from ccs-back's for over an hour (stall)"
    ]


def install_newer(monitored, *changed: str) -> None:
    """Install release 2: release 1 with a newline added to each file changed names."""
    shutil.copytree(monitored.release(1), monitored.release(2))
    for path in changed:
        with open(next(monitored.release(2).glob(path)), "a") as file:
            file.write("\n")


def test_an_older_site_release_differing_only_in_backend_signer_files_and_docs_is_checked(
    monitored,
):
    install_newer(
        monitored,
        "deploy/backend/values.py",
        "deploy/signer/release.py",
        "deploy/README.md",
    )
    monitored.monitor(release=2)
    assert monitored.failures() == []
    assert set(ALWAYS) <= set(monitored.site_server.requested)


@pytest.mark.parametrize(
    "changed",
    [
        "deploy/web/update.py",
        "deploy/guards/site.py",
        "deploy/render/content.py",
        "dist/_astro/*.css",
    ],
)
def test_an_older_site_release_with_other_site_files_alerts_and_compares_no_page(
    monitored, changed
):
    install_newer(monitored, changed)
    monitored.failing_for("old-release", 700)
    monitored.monitor(release=2)
    assert monitored.site_server.requested == ["status.json"]
    assert monitored.server.alerts() == [
        "ccs monitor: the site runs release 1, older than release 2 here (old-release)"
    ]


CRASHED = "ccs monitor: the monitor crashed or timed out (monitor)"


def test_a_run_that_cannot_make_its_folders_alerts_as_a_crash(monitored):
    shutil.rmtree(monitored.state / "releases")
    (monitored.state / "releases").symlink_to("/dev/full")
    monitored.failing_for("monitor", 700)
    monitored.monitor(refusal="File exists")
    assert monitored.server.alerts() == [CRASHED]


def heartbeat_url(monitored, url: str) -> None:
    (monitored.server.credentials / "heartbeat_url").write_text(f"{url}\n")


def test_a_run_that_ends_requests_the_heartbeat_url_once(monitored):
    """The fake server answers 404, so a refused heartbeat also fails no run."""
    heartbeat_url(monitored, f"{monitored.server.url}/heartbeat")
    assert "heartbeat not sent" in monitored.monitor().stderr
    assert monitored.server.calls("/heartbeat") == 1
    assert not (monitored.state / "run").exists()


def test_a_crashed_run_requests_no_heartbeat(monitored):
    heartbeat_url(monitored, f"{monitored.server.url}/heartbeat")
    shutil.rmtree(monitored.state / "releases/1/dist/templates")
    (monitored.state / "rendered").unlink()
    monitored.monitor(refusal="TemplateNotFound")
    assert monitored.server.calls("/heartbeat") == 0


def test_a_crash_alerts_and_a_good_run_clears_it(monitored):
    shutil.rmtree(monitored.state / "releases/1/dist/templates")
    (monitored.state / "rendered").unlink()
    monitored.failing_for("monitor", 700)
    monitored.monitor(refusal="monitor.py: the render failed, or took more than 300 s")
    assert monitored.server.alerts() == [CRASHED]
    shutil.rmtree(monitored.state / "releases/1")
    monitored.monitor()
    assert monitored.failures() == []


def test_a_site_on_a_commit_off_ccs_backs_history_alerts_after_an_hour(monitored):
    trust = ("-c", "safe.directory=*")
    old = git(monitored.checkout, *trust, "rev-parse", "HEAD")
    git(monitored.checkout, *trust, "commit", "-q", "--allow-empty", "-m", "newer")
    tree = f"{old}^{{tree}}"
    side = git(monitored.checkout, *trust, "commit-tree", tree, "-p", old, "-m", "side")
    monitored.set_status(commit=side)
    monitored.monitor()
    monitored.age("stall", 3700)
    monitored.monitor()
    assert monitored.server.alerts() == [
        "ccs monitor: the site's commit has differed from ccs-back's for over an hour (stall)"
    ]


def test_a_run_whose_alert_is_not_sent_requests_no_heartbeat(monitored):
    heartbeat_url(monitored, f"{monitored.server.url}/heartbeat")
    monitored.flip("index.html")
    monitored.monitor()
    before = monitored.server.calls("/heartbeat")
    (monitored.server.credentials / "alert_url").write_text("http://127.0.0.1:9/x\n")
    monitored.age(page("index.html"), 700)
    assert "alert not sent" in monitored.monitor().stderr
    assert monitored.server.calls("/heartbeat") == before
