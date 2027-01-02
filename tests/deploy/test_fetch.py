"""fetch.py and merge_requests.py: the content the web server fetches from GitLab."""

import contextlib
import json
import re
import shutil
import socket
import ssl
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fetching import cut_limit, git
from harness import DEPLOY, EXAMPLE, run, stand_in
from monitoring import SiteServer, certificate


@pytest.fixture
def fetched(fetcher):
    """Return a fetcher after one good first fetch, with fresh applied values."""
    applied(fetcher, int(time.time()))
    fetcher.values(1)
    fetcher.fetch()
    return fetcher


def applied(fetcher, updated):
    (fetcher.ccs / "state").mkdir(exist_ok=True)
    (fetcher.ccs / "state/values").write_text(f"updated {updated}\n")


def read(fetcher, path):
    return (fetcher.ccs / "in" / path).read_text()


def adds(fetcher):
    """Return the files that each open merge request adds, by its number."""
    merge_requests = json.loads(read(fetcher, "open.json"))
    return {mr["iid"]: mr["adds"] for mr in merge_requests if mr["adds"]}


def requests(fetcher):
    return len(fetcher.server.log("access.log"))


def test_a_first_fetch_links_the_head_tree_and_writes_the_merge_requests(fetcher):
    fetcher.values(1)
    fetcher.fetch()
    repo, _ = fetcher.content()
    assert repo == fetcher.tree(fetcher.tip())
    proposals = list((fetcher.ccs / "in/repo/proposals").glob("*.md"))
    assert len(proposals) == len(list((EXAMPLE / "proposals").glob("*.md")))
    assert read(fetcher, "repo/mr/merged.tsv").startswith("1\t")
    merge_requests = json.loads(read(fetcher, "open.json"))
    assert len(merge_requests) == 3
    fields = "iid title author web_url created_at adds upvotes downvotes"
    assert set(merge_requests[0]) == set(fields.split())
    assert adds(fetcher) == {3: ["idea.md"]}


def test_a_curlrc_in_home_changes_no_request_to_gitlab(fetcher, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".curlrc").write_text("proxy = http://127.0.0.1:9\n")
    fetcher.values(1)
    fetcher.fetch(HOME=str(home))
    assert adds(fetcher) == {3: ["idea.md"]}


@pytest.mark.parametrize(
    "variable, path", [("HOME", "."), ("GIT_CONFIG_SYSTEM", ".gitconfig")]
)
def test_no_git_config_file_moves_the_proposals_fetch(
    fetcher, tmp_path, variable, path
):
    redirect = '[url "file:///nonexistent"]\n\tinsteadOf = file://\n'
    (tmp_path / ".gitconfig").write_text(redirect)
    fetcher.values(1)
    fetcher.fetch(**{variable: str(tmp_path / path)})
    repo, _ = fetcher.content()
    assert repo == fetcher.tree(fetcher.tip())


def test_the_same_gitlab_line_within_the_hour_makes_no_call(fetched):
    before = requests(fetched)
    fetched.fetch()
    assert fetched.server.log("access.log")[before:] == []


def test_a_new_gitlab_line_calls_the_api_and_reuses_cached_diffs(fetched):
    content, before = fetched.content(), requests(fetched)
    fetched.values(2)
    fetched.fetch()
    assert requests(fetched) > before
    assert fetched.content() == content
    assert fetched.server.calls("merge_requests/3/diffs") == 1


def test_a_push_with_a_byte_that_isnt_utf_8_still_calls_the_api(fetched):
    before = requests(fetched)
    fetched.values(2)
    with open(fetched.ccs / "in/values", "ab") as push:
        push.write(b"\xff\n")
    fetched.fetch()
    assert requests(fetched) > before


def test_fetch_follows_a_new_commit_and_a_force_push(fetched):
    fetched.commit("new-one.md")
    fetched.values(3)
    fetched.fetch()
    assert fetched.content()[0] == fetched.tree(fetched.tip())
    fetched.rewrite()
    fetched.values(4)
    fetched.fetch()
    assert fetched.content()[0] == fetched.tree(fetched.tip())
    assert len(list((fetched.ccs / "fetch/trees").iterdir())) == 2


@pytest.fixture
def many(fetched):
    """Return a fetcher that has fetched 150 merge requests, over two pages."""
    fetched.mrs(150)
    files = [("tab\there.md", True), ("nl\nhere.md", True), ("ok.md", True)]
    fetched.server.changes(150, files)
    fetched.values(5)
    fetched.fetch()
    return fetched


def test_150_merge_requests_arrive_in_api_order_over_pages(many):
    iids = [mr["iid"] for mr in json.loads(read(many, "open.json"))]
    assert iids == list(range(150, 0, -1))
    assert many.server.calls("/api/graphql after=100") == 1


def test_paths_with_a_tab_or_newline_are_left_out(many):
    assert adds(many) == {150: ["ok.md"], 3: ["idea.md"]}


def test_an_idea_with_a_picture_still_shows(many):
    many.server.changes(151, [("pic.png", True), ("new.md", True), ("a/b.md", True)])
    many.mrs(151)
    many.values(6)
    many.fetch()
    assert adds(many)[151] == ["new.md"]


def test_a_merge_requests_files_are_read_up_to_the_second(many):
    """The render reads a merge request's file only when it adds just one."""
    many.server.changes(151, [(f"f{number:03}.md", True) for number in range(101)])
    many.mrs(151)
    many.values(6)
    many.fetch()
    assert len(adds(many)[151]) == 2
    assert many.server.calls("merge_requests/151/diffs") == 1


def test_over_1000_open_merge_requests_fails(fetched):
    fetched.mrs(1000)
    fetched.values(6)
    fetched.fetch()
    assert len(json.loads(read(fetched, "open.json"))) == 1000
    fetched.mrs(1001)
    fetched.values(7)
    fetched.fetch(refusal="more than 1000 entries")


def test_one_failing_merge_request_is_left_out_and_retried(fetched):
    """The first fetch got no diffs for it, which GitLab may not have worked out yet."""
    fetched.server.changes(2, [("two.md", True)])
    fetched.server.fail_changes(2)
    fetched.values(11)
    fetched.fetch()
    assert adds(fetched) == {3: ["idea.md"]}
    assert not list((fetched.ccs / "fetch/changes").glob("2.*"))
    fetched.server.fail_changes(2, False)
    fetched.values(12)
    fetched.fetch()
    assert adds(fetched) == {3: ["idea.md"], 2: ["two.md"]}


def test_a_new_merge_request_shows_as_soon_as_gitlab_knows_its_files(fetched):
    now = datetime.now(UTC).isoformat()
    fetched.server.set_merge_requests([{"iid": 9, "sha": "9" * 40, "updated_at": now}])
    fetched.values(13)
    fetched.fetch()
    assert adds(fetched) == {}
    fetched.server.changes(9, [("nine.md", True)])
    fetched.values(13)
    fetched.fetch()
    assert adds(fetched) == {9: ["nine.md"]}


def test_an_older_idea_with_a_new_commit_comes_back_with_the_next_push(fetched):
    now = datetime.now(UTC).isoformat()
    changed = {"iid": 3, "sha": "3" * 40, "updated_at": now, "created_at": "2020-01-01"}
    fetched.server.set_merge_requests([changed])
    fetched.server.fail_changes(3)
    fetched.values(14)
    fetched.fetch()
    assert adds(fetched) == {}
    fetched.server.fail_changes(3, False)
    fetched.values(14)
    fetched.fetch()
    assert adds(fetched) == {3: ["idea.md"]}


def test_a_closed_merge_request_is_no_longer_an_idea(fetched):
    closed = {"iid": 3, "sha": "3" * 40, "state": "closed"}
    fetched.server.set_merge_requests([closed])
    fetched.values(15)
    fetched.fetch()
    assert json.loads(read(fetched, "open.json")) == []


def test_a_new_release_fetches_and_exports_at_the_next_push(fetched, tmp_path):
    before, _ = fetched.content()
    deploy = shutil.copytree(DEPLOY, tmp_path / "2/deploy")
    run(deploy / "web/fetch.py", env=fetched.env)
    after, _ = fetched.content()
    assert Path(before).name != Path(after).name == f"2-{fetched.tip()}"


def test_a_failing_api_fails_the_fetch_and_keeps_the_content(fetched):
    fetched.server.fail()
    fetched.values(16)
    content = fetched.content()
    failed = fetched.fetch(refusal="fetch: content failed")
    assert "GitLab's list didn't load" in failed.stderr
    assert fetched.content() == content


def test_one_500_is_retried(fetched):
    fetched.server.fail_once()
    fetched.values(40)
    fetched.fetch()
    assert fetched.server.failed_once()


def test_a_failed_git_rev_parse_fails_the_fetch(fetched, tmp_path):
    script = (
        '#!/bin/sh\ncase "$*" in *rev-parse*) exit 1 ;; esac\nexec /usr/bin/git "$@"\n'
    )
    content = fetched.content()
    fetched.values(30)
    path = stand_in(tmp_path / "bin", "git", script)
    fetched.fetch(refusal="fetch: content failed", PATH=path)
    assert fetched.content() == content


@pytest.mark.parametrize(
    "command, slow", [("git", "*fetch*"), ("curl", "*/api/graphql*")]
)
def test_a_gitlab_slower_than_the_steps_limit_fails_the_fetch(
    fetched, tmp_path, command, slow
):
    """Each limit is cut to 1 s, and the real ones are logged.

    A new commit makes the run take every step.
    """
    limits = tmp_path / "limits"
    deploy = shutil.copytree(DEPLOY, tmp_path / "1/deploy")
    limits.write_text(f"{cut_limit(deploy)}\n")
    short = f'#!/bin/sh\necho "$1" >>{limits}\nshift\nexec /usr/bin/timeout 1 "$@"\n'
    stand_in(tmp_path / "bin", "timeout", short)
    fetched.commit("new-one.md")
    fetched.values(32)
    script = f'case "$*" in {slow}) sleep 60 ;; esac\nexec /usr/bin/{command} "$@"\n'
    path = stand_in(tmp_path / "bin", command, f"#!/bin/sh\n{script}")
    env = {**fetched.env, "PATH": path}
    run(deploy / "web/fetch.py", refusal="fetch: content failed", env=env)
    assert (fetched.alerts / "fetch").exists()
    unit = (DEPLOY / "web/ccs-fetch.service").read_text()
    units_limit = int(re.search(r"^TimeoutStartSec=(\d+)$", unit, re.M)[1])
    assert sum(map(int, limits.read_text().split())) < units_limit


def alert_state(fetcher, name, since, sent, text):
    """Write a check's alert state, as an earlier run would have left it."""
    fetcher.alerts.mkdir(parents=True, exist_ok=True)
    (fetcher.alerts / name).write_text(f"{since} {sent} {text}\n")


FAILED = "ccs: content fetches have failed for 50 minutes"
STALE = "ccs: no values from the backend applied for over 10 minutes"


def test_no_fetch_alert_without_a_fetch_attempt(fetched):
    """A run with no attempt keeps the alert's state, so its hold keeps counting."""
    since = int(time.time()) - 3100
    alert_state(fetched, "fetch", since, 0, FAILED)
    fetched.fetch()
    assert fetched.server.alerts() == []
    state = fetched.alerts / "fetch"
    assert (state.read_text() if state.exists() else None) == f"{since} 0 {FAILED}\n"


def test_a_first_failed_fetch_does_not_alert_at_once(fetched):
    fetched.server.fail()
    fetched.values(18)
    fetched.fetch(refusal="fetch: content failed")
    assert fetched.server.alerts() == []


def test_fetches_failing_for_50_minutes_alert_once_an_hour_then_resolve(fetched):
    fetched.server.fail()
    alert_state(fetched, "fetch", int(time.time()) - 3100, 0, FAILED)
    fetched.values(18)
    fetched.fetch(refusal="fetch: content failed")
    assert fetched.server.alerts() == [f"{FAILED} (fetch)"]
    fetched.values(19)
    fetched.fetch(refusal="fetch: content failed")
    assert len(fetched.server.alerts()) == 1
    an_hour_ago = int(time.time()) - 3100
    alert_state(fetched, "fetch", an_hour_ago - 100, an_hour_ago, FAILED)
    fetched.values(21)
    fetched.fetch(refusal="fetch: content failed")
    assert len(fetched.server.alerts()) == 2
    fetched.server.fail(False)
    fetched.values(20)
    fetched.fetch()
    assert fetched.server.alerts()[-1] == f"resolved: {FAILED} (fetch)"
    assert not (fetched.alerts / "fetch").exists()


def test_stale_values_alert_at_once_once_an_hour_then_resolve(fetched):
    applied(fetched, int(time.time()) - 700)
    fetched.fetch()
    assert fetched.server.alerts() == [f"{STALE} (stale-values)"]
    fetched.fetch()
    assert len(fetched.server.alerts()) == 1
    an_hour_ago = int(time.time()) - 3100
    alert_state(fetched, "stale-values", an_hour_ago - 100, an_hour_ago, STALE)
    fetched.fetch()
    assert len(fetched.server.alerts()) == 2
    applied(fetched, int(time.time()))
    fetched.fetch()
    assert fetched.server.alerts()[-1] == f"resolved: {STALE} (stale-values)"


def test_an_alert_channel_that_is_down_holds_up_no_new_proposal(fetched):
    applied(fetched, int(time.time()) - 700)
    fetched.server.fail_alerts()
    fetched.commit("new-one.md")
    fetched.values(41)
    fetched.fetch()
    assert fetched.content()[0] == fetched.tree(fetched.tip())


def test_a_full_disk_still_sends_the_alert_that_is_due(fetched):
    applied(fetched, int(time.time()) - 700)
    (fetched.ccs / "fetch/last-fetch").unlink()
    (fetched.ccs / "fetch/last-fetch").symlink_to("/dev/full")
    fetched.values(40)
    fetched.fetch(refusal="No space left on device")
    assert fetched.server.alerts() == [f"{STALE} (stale-values)"]


def test_a_moved_address_alerts_at_once_naming_both_proposals(fetched):
    address, own, unused = ("8" + char * 94 for char in "ABC")
    # c shows its own address, and d shows none
    shown = {"b": address, "c": own, "d": "-"}
    rows = [
        f"proposal {n} raised=0 contributions=0 address={a}" for n, a in shown.items()
    ]
    rows += [f"updated {int(time.time())}", f"pin a {address}", f"pin c {own}"]
    rows += [f"pin d {unused}", ""]
    (fetched.ccs / "state/values").write_text("\n".join(rows))
    fetched.fetch()
    moved = "ccs: a donation address moved: b shows the address of a (moved-address)"
    assert fetched.server.alerts() == [moved]


@pytest.fixture
def stalling():
    """Return a port that takes connections and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        yield listener.getsockname()[1]


def test_a_gitlab_that_stalls_makes_the_fetch_give_up(fetched, stalling, tmp_path):
    """A stand-in cuts git's stall limit from 60 s to 1 s."""
    script = """#!/bin/sh
for arg; do
  shift
  [ "$arg" = http.lowSpeedTime=60 ] && arg=http.lowSpeedTime=1
  set -- "$@" "$arg"
done
exec /usr/bin/git "$@"
"""
    path = stand_in(tmp_path / "bin", "git", script)
    fetched.values(31)
    origin = f"http://127.0.0.1:{stalling}/p.git"
    fetched.fetch(refusal="fetch: content failed", PROPOSALS_GIT=origin, PATH=path)
    assert (fetched.alerts / "fetch").exists()


def test_a_tag_named_master_does_not_hide_the_branch(fetcher):
    tip = fetcher.tip()
    git(fetcher.origin, "tag", "master", "master~1")
    fetcher.values(1)
    fetcher.fetch()
    assert fetcher.content()[0] == fetcher.tree(tip)


@pytest.mark.parametrize(
    "updated",
    ["1762600000x", str(int(time.time()) + 86400)],
    ids=["hand-edited", "in the future"],
)
def test_an_unusable_updated_line_still_fetches_and_alerts(fetcher, updated):
    applied(fetcher, updated)
    fetcher.values(1)
    fetcher.fetch()
    assert fetcher.server.alerts() == [f"{STALE} (stale-values)"]


@pytest.mark.parametrize(
    "tried",
    [str(int(time.time()) - 3300), "\0" * 10, str(int(time.time()) + 86400)],
    ids=["55 minutes ago", "damaged", "in the future"],
)
def test_the_same_gitlab_line_calls_the_api_after_55_minutes(fetched, tried):
    before = requests(fetched)
    (fetched.ccs / "fetch/last-fetch").write_text(f"{tried}\n")
    fetched.fetch()
    assert requests(fetched) > before


def test_a_head_sha_that_is_no_hash_names_no_cache_file(fetched):
    fetched.server.set_merge_requests([{"iid": 3, "sha": "/../../../in/values"}])
    fetched.values(8)
    fetched.fetch()
    assert adds(fetched) == {}


def test_a_gitlab_whose_certificate_does_not_verify_gives_no_proposals(
    fetched, tmp_path
):
    """Anyone on the network could answer in its place."""
    content = fetched.content()
    fetched.commit("late.md")
    git(fetched.origin, "update-server-info")
    impostor = SiteServer(certificate(tmp_path / "gitlab.pem", 1))
    impostor.serve(fetched.origin)
    fetched.values(60)
    fetched.fetch(refusal="fetch: content failed", PROPOSALS_GIT=impostor.url)
    impostor.stop()
    assert fetched.content() == content


def test_a_gitlab_whose_certificate_does_not_verify_gives_no_merge_requests(
    fetched, tmp_path
):
    content, httpd = fetched.content(), fetched.server.httpd
    fetched.mrs(4)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certificate(tmp_path / "gitlab.pem", 1))
    httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    fetched.values(61)
    api = fetched.env["GITLAB_API"].replace("http:", "https:")
    fetched.fetch(refusal="fetch: content failed", GITLAB_API=api)
    assert fetched.content() == content


def empty_objects(repo: Path) -> None:
    for path in (repo / "objects").rglob("*"):
        if path.is_file():
            path.chmod(0o644)
            path.write_text("")


def empty_proposal(repo: Path) -> None:
    blob = run(
        "git", "-C", repo, "rev-parse", "master:example-funding.md"
    ).stdout.strip()
    path = repo / "objects" / blob[:2] / blob[2:]
    path.chmod(0o644)
    path.write_text("")


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(empty_objects, id="empty objects"),
        pytest.param(empty_proposal, id="one empty proposal"),
        pytest.param(
            lambda repo: (repo / "refs/heads/master.lock").touch(), id="a lock"
        ),
        pytest.param(
            lambda repo: (repo / "refs/heads/master").write_text(""), id="an empty ref"
        ),
        pytest.param(
            lambda repo: (repo / "config").write_text(""), id="an empty config"
        ),
        pytest.param(lambda repo: (repo / "HEAD").write_text(""), id="an empty HEAD"),
    ],
)
def test_a_damaged_copy_of_the_proposals_repairs_itself(fetched, damage):
    damage(fetched.ccs / "fetch/proposals.git")
    fetched.commit("late.md")
    fetched.values(50)
    # git need not mind the damage, so the first fetch may also work
    with contextlib.suppress(pytest.fail.Exception):
        fetched.fetch()
    fetched.fetch()
    assert (fetched.ccs / "in/repo/proposals/late.md").exists()
