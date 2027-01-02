"""lib.py, gittree.py and alerts.py: what the deploy scripts share."""

import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from render import runner
from shared import gittree, history, lib
from shared.alerts import Alerts
from fetching import merge, new_repository
from harness import GIT_USER, bomb, run, stand_in


DAY = "2026-11-20"
# each file, by the merge request of ccs-proposals that added it
MERGED = f"7\t{DAY}\ta.md\n8\t{DAY}\tb c.md\n\t\td.md\n"


@pytest.fixture
def merged(tmp_path, monkeypatch):
    """Return a repository whose merge commits add files, as GitLab writes them."""
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"{DAY}T12:00:00Z")
    repo = tmp_path / "repo"
    new_repository(repo)
    for branch, name, request in [
        ("one", "a.md", "monero-project/ccs-proposals!7"),
        ("two", "b c.md", "monero-project/ccs-proposals!8"),
        ("three", "d.md", "other/project!9"),
        ("four", "e\tf.md", "monero-project/ccs-proposals!10"),
    ]:
        merge(repo, branch, name, "x\n", request)
    note = "See merge request monero-project/ccs-proposals!11"
    run("git", "-C", repo, "commit", "-q", "--allow-empty", "-m", note)
    return repo


def test_export_tree_maps_each_file_to_the_merge_request_that_added_it(
    merged, tmp_path
):
    # a later change to a file does not move it
    merge(merged, "five", "a.md", "y\n", "monero-project/ccs-proposals!12")
    out = tmp_path / "out"
    history.export_tree(merged / ".git", "master", out)
    assert (out / "proposals/a.md").is_file()
    assert (out / "proposals/b c.md").is_file()
    assert (out / "mr/merged.tsv").read_text() == MERGED


def test_export_tree_takes_gitlabs_merge_request_line_the_last(merged, tmp_path):
    """A merge request's description can quote another's line."""
    quoted = "monero-project/ccs-proposals!7\n\nSee merge request "
    merge(merged, "five", "g.md", "x\n", quoted + "monero-project/ccs-proposals!12")
    history.export_tree(merged / ".git", "master", tmp_path / "out")
    assert f"12\t{DAY}\tg.md\n" in (tmp_path / "out/mr/merged.tsv").read_text()


def test_export_tree_keeps_the_merge_request_and_the_old_name_of_a_renamed_file(
    merged, tmp_path
):
    request = "See merge request monero-project/ccs-proposals!12"
    run("git", "-C", merged, "mv", "a.md", "g.md")
    run("git", "-C", merged, "commit", "-q", "-m", request)
    history.export_tree(merged / ".git", "master", tmp_path / "out")
    assert f"7\t{DAY}\tg.md\ta.md\n" in (tmp_path / "out/mr/merged.tsv").read_text()


def test_export_tree_maps_a_name_that_was_once_a_folder(merged, tmp_path):
    (merged / "g.md").mkdir()
    merge(merged, "five", "g.md/x", "x\n", "monero-project/ccs-proposals!12")
    run("git", "-C", merged, "rm", "-q", "-r", "g.md")
    run("git", "-C", merged, "commit", "-q", "-m", "remove g.md")
    merge(merged, "six", "g.md", "x\n", "monero-project/ccs-proposals!13")
    history.export_tree(merged / ".git", "master", tmp_path / "out")
    assert f"13\t{DAY}\tg.md\n" in (tmp_path / "out/mr/merged.tsv").read_text()


def test_check_tree_size_refuses_a_tree_one_entry_past_its_cap(merged):
    """The four files of the tip count against a cap of three."""
    gittree.check_tree_size(merged / ".git", "master", 4, 1000000)
    with pytest.raises(lib.Stop, match="holds more than 3 entries"):
        gittree.check_tree_size(merged / ".git", "master", 3, 1000000)


def test_export_tree_refuses_a_commit_of_endless_folders(merged, tmp_path):
    commit = bomb(merged, "master")
    with pytest.raises(lib.Stop, match="holds more than 5000 entries"):
        history.export_tree(merged / ".git", commit, tmp_path / "out")


def test_export_tree_refuses_a_commit_too_big_for_the_render(merged, tmp_path):
    merge(merged, "big", "big.md", "0" * 10_000_001, "monero-project/ccs-proposals!12")
    with pytest.raises(lib.Stop, match="or 10000000 bytes"):
        history.export_tree(merged / ".git", "master", tmp_path / "out")


def test_export_tree_writes_each_file_as_the_tree_holds_it(merged, tmp_path):
    """Not as a .gitattributes in the tree says, which could grow it."""
    request = "monero-project/ccs-proposals!12"
    merge(merged, "attributes", ".gitattributes", "*.md export-subst\n", request)
    merge(merged, "grows", "g.md", "$Format:%B$\n", request)
    # from the checkout, as the monitor archives one, whose own attributes count
    history.export_tree(merged, "master", tmp_path / "out")
    assert (tmp_path / "out/proposals/g.md").read_text() == "$Format:%B$\n"


def test_export_tree_reads_no_file_an_old_commit_added(merged, tmp_path):
    """A million paths that one merge added and the next took away cost nothing."""
    git = ["git", "-C", merged]
    blob = run(*git, "hash-object", "-w", "--stdin", input="x").stdout.strip()
    entry = f"100644 blob {blob}\tx.md\n"
    for _ in range(6):
        tree = run(*git, "mktree", input=entry).stdout.strip()
        entry = "".join(f"040000 tree {tree}\t{n}\n" for n in range(10))
    tree = run(*git, "mktree", input=run(*git, "ls-tree", "master").stdout + entry)
    added = "See merge request monero-project/ccs-proposals!12"
    merge = run(
        *git, *GIT_USER, "commit-tree", tree.stdout.strip(), "-p", "master", "-m", added
    )
    before = run(*git, "rev-parse", "master^{tree}").stdout.strip()
    taken = run(
        *git, *GIT_USER, "commit-tree", before, "-p", merge.stdout.strip(), "-m", "x"
    )
    start = time.monotonic()
    history.export_tree(merged, taken.stdout.strip(), tmp_path / "out")
    assert time.monotonic() - start < 3
    assert (tmp_path / "out/mr/merged.tsv").read_text() == MERGED


def test_export_tree_fails_when_the_history_cannot_be_read(merged, tmp_path, capfd):
    """The tip lists, but its parent is missing, so git rev-list stops."""
    git = ["git", "-C", merged]
    tree = run(*git, "rev-parse", "master^{tree}").stdout.strip()
    who = "t <t@example.org> 0 +0000"
    body = f"tree {tree}\nparent {'1' * 40}\nauthor {who}\ncommitter {who}\n\nx\n"
    tip = run(*git, "hash-object", "-t", "commit", "-w", "--stdin", input=body)
    with pytest.raises(OSError, match="git exited"):
        history.export_tree(merged, tip.stdout.strip(), tmp_path / "out")


def test_export_tree_fails_on_an_unknown_commit(merged, tmp_path):
    unknown = "0" * 39 + "1"
    with pytest.raises(OSError, match="git exited 128"):
        history.export_tree(merged / ".git", unknown, tmp_path / "out")


class AlertFolder:
    """alerts.py's rule in a folder of its own, posting to the fake server."""

    def __init__(self, root, server):
        self.dir, self.server = root / "alerts", server

    def run(self, now, *checks, send=True):
        """Run alerts.py's checks at the time now, then send what they queued."""
        run = Alerts(self.dir, now)
        for check in checks:
            run.check(*check)
        if send:
            return run.send()

    def state(self, name):
        path = self.dir / name
        return path.read_text().strip() if path.exists() else None


@pytest.fixture
def alerts(tmp_path, server, monkeypatch):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(server.credentials))
    return AlertFolder(tmp_path, server)


def test_an_alert_waits_for_its_hold(alerts):
    alerts.run(1000, ("a", 1, 600, 9999, "A broke"))
    assert alerts.server.alerts() == []
    assert alerts.state("a") == "1000 0 A broke"
    alerts.run(1600, ("a", 1, 600, 9999, "A broke"))
    assert alerts.server.alerts() == ["A broke (a)"]


def test_an_alert_fires_once_within_its_repeat(alerts):
    alerts.run(1000, ("a", 1, 0, 9999, "A broke"))
    alerts.run(1600, ("a", 1, 0, 9999, "A broke"))
    assert alerts.server.alerts() == ["A broke (a)"]


def test_a_pass_after_an_alert_sends_resolved_and_clears_the_state(alerts):
    alerts.run(1000, ("a", 1, 0, 9999, "A broke"))
    alerts.run(1100, ("a", 0, 0, 9999, "A is fine"))
    assert alerts.server.alerts() == ["A broke (a)", "resolved: A broke (a)"]
    assert alerts.state("a") is None


def test_a_failed_send_changes_no_state_and_is_retried_as_one_message(alerts):
    alerts.server.fail_alerts()
    alerts.run(3000, ("b", 1, 0, 9999, "B"), ("c", 1, 0, 9999, "C"))
    assert alerts.state("b") == "3000 0 B"
    alerts.server.fail_alerts(False)
    alerts.run(3100, ("b", 1, 0, 9999, "B"), ("c", 1, 0, 9999, "C"))
    assert alerts.server.alerts() == ["B (b)|C (c)"]
    assert alerts.state("b") == "3000 3100 B"


def test_a_recovery_before_the_hold_is_silent(alerts):
    alerts.run(3200, ("d", 1, 600, 9999, "D"))
    alerts.run(3300, ("d", 0, 600, 9999, "D"))
    assert alerts.server.alerts() == []
    assert alerts.state("d") is None


def test_an_alert_repeats_after_its_repeat_time_with_the_newest_text(alerts):
    alerts.run(4000, ("e", 1, 0, 3600, "release 5 fails"))
    alerts.run(5000, ("e", 1, 0, 3600, "release 5 fails"))
    alerts.run(7600, ("e", 1, 0, 3600, "release 6 fails"))
    assert alerts.server.alerts() == ["release 5 fails (e)", "release 6 fails (e)"]


def test_nothing_to_send_posts_nothing(alerts):
    alerts.run(8000)
    assert alerts.server.alerts() == []


def test_a_killed_runs_queued_alert_is_not_posted_later(alerts):
    alerts.run(100, ("k", 1, 0, 9999, "K"), send=False)
    alerts.run(200, ("k", 0, 0, 9999, "K"))
    assert alerts.server.alerts() == []
    assert alerts.state("k") is None


def test_the_alert_url_reaches_curl_on_stdin_never_in_its_arguments(
    alerts, tmp_path, monkeypatch
):
    script = f'#!/bin/sh\nprintf "%s\\n" "$@" >{tmp_path}/args\ncat >{tmp_path}/stdin\n'
    monkeypatch.setenv("PATH", stand_in(tmp_path / "bin", "curl", script))
    alerts.run(1, ("x", 1, 0, 9999, "@/etc/hostname"))
    arguments = (tmp_path / "args").read_text().splitlines()
    assert not any(alerts.server.url in argument for argument in arguments)
    assert f"url = {alerts.server.url}/alert" in (tmp_path / "stdin").read_text()
    assert arguments[-2:] == ["--data-raw", "@/etc/hostname (x)"]


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("http://127.0.0.1:9/x", id="a URL that refuses"),
        pytest.param("", id="an empty URL"),
        pytest.param(None, id="no credentials at all"),
    ],
)
def test_a_failed_post_is_logged(url, alerts, monkeypatch, capfd):
    if url is None:
        monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    else:
        (alerts.server.credentials / "alert_url").write_text(f"{url}\n")
    alerts.run(1, ("x", 1, 0, 9999, "X"))
    said = capfd.readouterr().err
    assert "alert not sent" in said
    assert not url or url not in said, "the log holds the secret address"


def test_alerts_go_through_the_proxy_all_proxy_names(alerts, monkeypatch):
    # an alert channel only the proxy reaches; the fake server logs any post
    (alerts.server.credentials / "alert_url").write_text("http://alert.invalid/\n")
    monkeypatch.setenv("ALL_PROXY", alerts.server.url)
    alerts.run(1000, ("a", 1, 0, 9999, "A broke"))
    assert alerts.server.alerts() == ["A broke (a)"]


def test_a_due_alert_stays_unsent_while_alerts_are_paused(alerts):
    (alerts.server.credentials / "alert_url").write_text("")
    alerts.run(100, ("p", 1, 0, 9999, "P"))
    assert alerts.state("p") == "100 0 P"


def test_a_restart_that_waits_a_week_alerts_and_names_the_machine(tmp_path):
    marker = Path("/run/reboot-required")
    marker.touch()
    early, late = Alerts(tmp_path, 0), Alerts(tmp_path, 7 * 86400)
    early.check_restart("backend")
    late.check_restart("backend")
    marker.unlink()
    assert early.queued == []
    assert "waits for a restart of the backend (restart)" in late.queued[0][0]


def test_an_unsigned_list_counts_as_empty(etc_ccs, tmp_path):
    (etc_ccs / "addresses.txt").write_text(f"{'8' + 'A' * 94} {'A' * 232}\n")
    verified = tmp_path / "addresses"
    runner.verify_list(verified)
    assert verified.read_text() == ""


def test_a_failed_consumer_leaves_no_producer_running(merged):
    merge(merged, "big", "big.md", "0" * 1_000_000, "monero-project/ccs-proposals!12")
    archive = gittree.git_archive(merged, "master")
    with pytest.raises(subprocess.CalledProcessError):
        lib.piped(archive, "false")
    assert archive.poll() is not None


def test_render_values_writes_only_the_renders_inputs(tmp_path):
    values, inputs, verified = tmp_path / "values", tmp_path / "in", tmp_path / "list"
    values.write_text("updated 1000000000\n")
    inputs.mkdir()
    verified.write_text("")
    runner.write_values(values, inputs, verified)
    assert sorted(os.listdir(inputs)) == ["addresses", "site", "values"]


@pytest.mark.parametrize("control", ["\n", "\x1b", "\u202e"])
def test_a_text_holding_a_control_character_posts_it_escaped(alerts, control):
    alerts.run(1000, ("a", 1, 0, 9999, f"A{control}resolved: B"))
    assert alerts.server.alerts() == [f"A{ascii(control)[1:-1]}resolved: B (a)"]


def test_a_post_names_20_alerts_and_leaves_the_rest_to_the_next_run(alerts, capsys):
    failing = [(f"a{i}", 1, 0, 9999, "A") for i in range(25)]
    assert not alerts.run(1000, *failing)
    assert "A (a24)" in capsys.readouterr().err
    assert alerts.run(1001, *failing)
    first, second = alerts.server.alerts()
    assert first.split("|")[20:] == ["and 5 more next run"]
    assert second.split("|") == [f"A (a{i})" for i in range(20, 25)]


def test_page_alerts_wait_for_every_other_alert(alerts):
    pages = [(f"page-{i}", 1, 0, 9999, "P") for i in range(25)]
    alerts.run(1000, *pages, ("wrong-address", 1, 0, 9999, "W"))
    assert alerts.server.alerts()[0].startswith("W (wrong-address)")


def test_a_check_that_crashes_refuses():
    assert not lib.accepts(lambda: 1 / 0)


@given(st.binary())
def test_any_alert_state_is_read_or_counts_as_none_never_a_crash(data):
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "a").write_bytes(data)
        Alerts(Path(folder), 1000).check("a", True, 600, 9999, "A")


def test_a_clock_jump_back_delays_no_alert_past_its_hold_or_repeat(alerts):
    check = ("a", 1, 600, 86400, "A")
    for now in [2_000_000_000, 1_000_000_000, 1_000_000_700]:
        alerts.run(now, check)
    assert alerts.server.alerts() == ["A (a)"]
    for now in [500_000_000, 500_086_400]:
        alerts.run(now, check)
    assert alerts.server.alerts() == ["A (a)", "A (a)"]
