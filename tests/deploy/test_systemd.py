"""Under systemd: both roles installed, the pipeline, nginx and the monitor."""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

import lib
from fake_tor import serve_socks
from fetching import Fetcher
from installing import CCS_BACK, PUSH_KEY, make_certificate, proposal
from monitoring import publish_merge_requests
from harness import DEPLOY, TAIL, run
from signing import ADDRESS_LIST, make_etc, publish, write_list
from web import CURL_HERE, A, B, C

BOOTED = Path("/proc/1/comm").read_text() == "systemd\n"
REASON = (
    "systemd is not PID 1 here: run the file with tests/deploy/run.sh, under "
    "rootless podman. If systemd still does not boot, raise the host's inotify "
    "limit: sudo sysctl -w fs.inotify.max_user_instances=1024"
)
if not BOOTED and os.environ.get("CI"):
    pytest.fail(REASON, pytrace=False)
pytestmark = pytest.mark.skipif(not BOOTED, reason=REASON)

ORIGIN = Path("/srv/origin.git")
PATHS_AND_TIMERS = """ccs-values.path ccs-monitor.timer ccs-fetch.path
    ccs-fetch.timer ccs-upgrade.timer""".split()
PIPELINE = """ccs-values.service ccs-push.service ccs-fetch.service
    ccs-update.service""".split()
FUNDING = "proposals/example-funding.html"
MONITOR = Path("/var/lib/private/ccs-monitor")
SETUP = "site-v1/deploy/setup.sh"
ANSWERS = f"127.0.0.1\nlocalhost\n127.0.0.1\n{CCS_BACK}\n\ny\nyes\n"
HOLD = Path("/etc/ccs/hold")


def systemctl(*args: str) -> str:
    return run("systemctl", *args).stdout


def journal(*units: str) -> str:
    names = [arg for unit in units for arg in ("-u", unit)]
    return run("journalctl", "--no-pager", "-q", "-n", str(TAIL), *names).stdout


def start(unit: str) -> None:
    if subprocess.run(["systemctl", "start", unit], timeout=300).returncode:
        pytest.fail(f"{unit} failed:\n{journal(unit)}", pytrace=False)


def get(path: str) -> tuple[int, str]:
    """Return the status and body of a page, as nginx serves it."""
    url = f"https://ccs.getmonero.org/{path}"
    out = run(*CURL_HERE, "-w", "%{http_code}", url).stdout
    return int(out[-3:]), out[:-3]


def outcomes(since: int) -> dict[str, str]:
    """Return the result of each pipeline unit's run after since, or "no run since".

    since is in monotonic microseconds, as systemd records starts. Without it,
    ccs-update would pass on the run that the install made.
    """
    found = {}
    for unit in PIPELINE:
        shown = systemctl("show", "-p", "Result,ExecMainStartTimestampMonotonic", unit)
        properties = dict(line.split("=", 1) for line in shown.splitlines())
        started = int(properties["ExecMainStartTimestampMonotonic"])
        found[unit] = properties["Result"] if started > since else "no run since"
    return found


def nginx_pid() -> str:
    return systemctl("show", "-P", "MainPID", "nginx").strip()


def text(path: str | Path) -> str:
    return Path(path).read_text().strip() if os.path.exists(path) else "no such file"


@pytest.fixture(scope="module")
def machine(tmp_path_factory, keys, host) -> None:
    """Set up both servers' outside world, nginx and ssh."""
    root = tmp_path_factory.mktemp("machine")
    fetcher = Fetcher(root, host)
    publish_merge_requests(host)
    shutil.copytree(fetcher.origin, ORIGIN)
    shutil.copytree(fetcher.work, CCS_BACK / "proposals")
    slugs = ["example-funding", "example-funded", "example-no-address"]
    rows = [proposal(slug, address, 2, 1.5) for slug, address in zip(slugs, [A, B, C])]
    stages = [{"stage": "Funding Required", "proposals": rows}]
    (CCS_BACK / "proposals.json").write_text(json.dumps(stages))
    (CCS_BACK / "complete.json").write_text("[]")

    publish(host.state, 1, keys)
    etc = make_etc(keys)
    write_list(ADDRESS_LIST, [A, B, C], keys)
    config = (DEPLOY / "config.example").read_text()
    config += f"RELEASES={host.url}\nGITLAB_API={host.api}\n"
    config += f"PROPOSALS_GIT=file://{ORIGIN}\n"
    (etc / "config").write_text(config)
    make_certificate()
    systemctl("start", "ssh", "nginx")


@pytest.fixture(scope="module")
def installed(machine, host, tmp_path_factory) -> Path:
    """Install both roles with setup.sh, after a wrong answer; return its folder."""
    Path("/etc/ssh/sshd_config.d/50-admin.conf").write_text(
        "PasswordAuthentication no\n"
    )
    ssh = Path("/root/.ssh")
    ssh.mkdir(mode=0o700, exist_ok=True)
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", ssh / "id_ed25519")
    shutil.copy(ssh / "id_ed25519.pub", ssh / "authorized_keys")
    (ssh / "known_hosts").write_text(run("ssh-keyscan", "127.0.0.1").stdout)
    operator = tmp_path_factory.mktemp("operator")
    for name in ["release-signers.gpg", "address-signers.gpg", ADDRESS_LIST.name]:
        shutil.copy(f"/etc/ccs/{name}", operator)
    shutil.copy(f"{ADDRESS_LIST}.asc", operator)
    (operator / "site-v1").mkdir()
    tar = host.state / "download/site-v1/ccs-site-v1.tar"
    run("tar", "-xf", tar, "-C", operator / "site-v1")
    run(SETUP, input=ANSWERS, cwd=operator, timeout=600)
    # git refuses a local repository owned by another user; live uses https://
    run("chown", "-R", "ccs-fetch:", ORIGIN)
    # a rootless container sets up no systemd credentials, so bind the key in place
    key = Path("/run/ccs-test-push-key")
    shutil.copy(PUSH_KEY, key)
    key.chmod(0o644)
    credential = Path("/etc/systemd/system/ccs-push.service.d/test-credential.conf")
    credential.parent.mkdir(exist_ok=True)
    target = "/run/credentials/ccs-push.service/push_key"
    credential.write_text(f"[Service]\nBindReadOnlyPaths={key}:{target}\n")
    systemctl("daemon-reload")
    return operator


def test_both_roles_install_and_start_their_paths_and_timers(installed):
    states = {
        unit: systemctl("show", "-P", "ActiveState", unit) for unit in PATHS_AND_TIMERS
    }
    assert states == dict.fromkeys(PATHS_AND_TIMERS, "active\n"), journal(
        *PATHS_AND_TIMERS
    )


def test_the_upgrade_unit_looks_for_the_next_release_as_its_role(installed, host):
    start("ccs-upgrade.service")
    assert host.calls("/download/site-v2/SHA256SUMS") == 1


@pytest.fixture(scope="module")
def pushed(installed) -> int:
    """Change ccs-back's JSON; return its time when the page shows A, or after 60 s."""
    since = time.monotonic_ns() // 1000
    (CCS_BACK / "proposals.json").touch()
    deadline = time.monotonic() + 60
    while A not in get(FUNDING)[1] and time.monotonic() < deadline:
        time.sleep(1)
    return since


def test_ccs_backs_json_reaches_the_served_page(pushed):
    assert A in get(FUNDING)[1], f"{outcomes(pushed)}\n{journal(*PIPELINE)}"


def test_the_served_page_shows_its_proposals_text(pushed):
    """The render makes it in a child process that lowers its own limits."""
    assert "An example proposal that still needs funding." in get(FUNDING)[1]


def test_each_unit_of_the_pipeline_ran_and_succeeded(pushed):
    success = dict.fromkeys(PIPELINE, "success")
    assert outcomes(pushed) == success, journal(*PIPELINE)


def test_the_fetchs_alert_state_is_in_memory_and_stays_after_the_run(pushed):
    assert Path("/run/ccs-fetch/alerts").is_dir()
    assert run("stat", "-f", "-c", "%T", "/run/ccs-fetch").stdout == "tmpfs\n"


def test_status_json_names_the_installed_release(pushed):
    code, body = get("status.json")
    assert code == 200, body
    assert json.loads(body)["release"] == 1


def test_the_push_lands_as_in_values_and_nowhere_else(pushed):
    assert set(os.listdir("/var/lib/ccs/in")) == {"mr", "repo", "values"}


def test_nginxs_pid_file_is_in_its_own_run_and_linked_for_log_rotation(installed):
    files = ["/run/nginx.pid", "/run/nginx/nginx.pid"]
    assert {path: text(path) for path in files} == dict.fromkeys(files, nginx_pid())


@pytest.mark.parametrize(
    "command, reason",
    [
        pytest.param(
            ("ls", "/run/systemd/private"),
            "No such file or directory",
            id="systemd's socket",
        ),
        pytest.param(
            ("touch", "/var/lib/ccs/x"),
            "Read-only file system",
            id="a write to the site",
        ),
    ],
)
def test_nginxs_sandbox_refuses(installed, command, reason):
    run("nsenter", "-t", nginx_pid(), "-m", *command, refusal=reason)


@pytest.mark.parametrize("action", ["reload", "restart"])
def test_nginx_still_serves_after_a(pushed, action):
    systemctl(action, "nginx")
    assert get("index.html")[0] == 200


def test_log_rotations_signal_makes_nginx_start_a_new_log(installed):
    log = Path("/var/log/nginx/access.log")
    log.rename(log.with_name("access.log.1"))
    run("/etc/init.d/nginx", "rotate", env={"_SYSTEMCTL_SKIP_REDIRECT": "1"})
    deadline = time.monotonic() + 5
    while text(log) in ("", "no such file") and time.monotonic() < deadline:
        get("index.html")
        time.sleep(0.2)
    assert text(log) not in ("", "no such file"), "nginx wrote no new access.log"


@pytest.fixture(scope="module")
def monitored(pushed) -> None:
    """Run the monitor once, under its unit."""
    # a stand-in takes Tor's socket; masked, Tor cannot take it back
    systemctl("stop", "tor", "tor@default")
    systemctl("mask", "tor@default")
    Path("/run/tor").mkdir(exist_ok=True)
    serve_socks(Path("/run/tor/socks"))
    trusted = "/usr/local/share/ca-certificates/ccs-test.crt"
    shutil.copy("/etc/ssl/ccs/fullchain.pem", trusted)
    run("update-ca-certificates")
    start("ccs-monitor.service")


def test_a_monitor_run_under_its_unit_finds_nothing_wrong(monitored):
    alerts = Path("/run/private/ccs-monitor/alerts")
    assert alerts.is_dir()
    assert {path.name: path.read_text() for path in alerts.glob("[!.]*")} == {}


def test_the_monitor_keeps_the_sites_release_where_the_upgrade_looks(monitored):
    assert [path.name for path in lib.SITE_RELEASES.iterdir()] == ["1"]


def test_the_monitor_renders_the_site_inside_its_view(monitored):
    assert A in text(MONITOR / "expected" / FUNDING)


def test_the_monitors_view_shows_ccs_backs_json_and_hides_a_wallet_beside_it(
    installed,
):
    wallet = Path("/srv/wallet.keys")
    wallet.write_text("")
    wallet.chmod(0o644)
    units = Path("/run/systemd/system")
    seen = Path("/run/ccs-view-test.out")
    script = f"ls -A /srv && cat {CCS_BACK}/proposals.json"
    (units / "ccs-view-test.service").write_text(
        f"[Service]\nType=oneshot\nDynamicUser=yes\nStandardOutput=file:{seen}\n"
        f"ExecStart=/bin/sh -c '{script}'\n"
    )
    (units / "ccs-view-test.service.d").mkdir()
    view = "/etc/systemd/system/ccs-monitor.service.d/view.conf"
    shutil.copy(view, units / "ccs-view-test.service.d")
    systemctl("daemon-reload")
    start("ccs-view-test.service")
    assert seen.read_text() == "ccs-back\n" + (CCS_BACK / "proposals.json").read_text()


def test_the_sandboxes_refused_nothing(monitored):
    logged = run("journalctl", "--no-pager", "-q", "-u", "ccs-*", "-u", "nginx").stdout
    error_log = Path("/var/log/nginx/error.log").read_text()
    calls = "bad system call|SIGSYS|Permission denied|Operation not permitted|status=31"
    files = "Permission denied|Operation not permitted|Read-only file system"
    refused = {
        "the units' journal": matching(calls, logged),
        "nginx's error log": matching(files, error_log),
    }
    assert refused == dict.fromkeys(refused, [])


def matching(pattern: str, log: str) -> list[str]:
    return [line for line in log.splitlines() if re.search(pattern, line, re.I)]


@pytest.mark.parametrize(
    "service",
    [
        "ccs-fetch.service",
        "ccs-update.service",
        "ccs-values.service",
        "ccs-push.service",
    ],
)
def test_no_burst_hits_a_start_limit(installed, service):
    """A sixth start within 10 s would be refused, and stop a path unit for good."""
    assert systemctl("show", "-P", "StartLimitIntervalUSec", service) == "0\n"


@pytest.mark.parametrize("size", [10_000_000, 50_000_000])
def test_a_status_json_up_to_any_size_ends_in_an_alert(monitored, size):
    """Parsing JSON of many empty objects takes 35 times its size in memory."""
    alerts = Path("/run/private/ccs-monitor/alerts")
    item = b'{"":{}},'
    body = b'{"merge_requests":[' + item * ((size - 30) // len(item)) + b"{}]}"
    Path("/var/lib/ccs/current/status.json").resolve().write_bytes(body)
    (alerts / "status").write_text(f"{int(time.time()) - 700} 0 -\n")
    owner = alerts.stat()
    os.chown(alerts / "status", owner.st_uid, owner.st_gid)
    subprocess.run(["systemctl", "start", "ccs-monitor.service"], timeout=600)
    invocation = systemctl("show", "-P", "InvocationID", "ccs-monitor.service")
    log = run("journalctl", "-q", f"_SYSTEMD_INVOCATION_ID={invocation.strip()}")
    assert "status.json is missing or malformed (status)" in log.stdout


def test_no_page_the_monitor_downloads_can_fill_the_disk(installed):
    """curl's --max-filesize counts the bytes it receives, not those it writes."""
    limit = systemctl("show", "-P", "LimitFSIZE", "ccs-monitor.service")
    assert int(limit) > lib.RELEASE_DOWNLOAD_CAP


@pytest.mark.parametrize(
    "public, refusal, step",
    [
        (f"{PUSH_KEY}.pub", "the push key must be", "[2/3] Installing the web server"),
        (
            "/etc/ssh/ssh_host_ed25519_key.pub",
            "the host key must be",
            "[3/3] Installing the backend",
        ),
    ],
)
def test_setup_hands_each_key_to_no_shell(installed, tmp_path, public, refusal, step):
    """A compromised machine's key file must not run code on the other."""
    public = Path(public)
    key = public.read_text()
    ran = tmp_path / "ran"
    public.write_text(f"{key.strip()}'; touch {ran}; '\n")
    try:
        setup = run(SETUP, input=ANSWERS, refusal=refusal, cwd=installed)
    finally:
        public.write_text(key)
    assert not ran.exists()
    assert step in setup.stdout.splitlines()


def test_setup_changes_nothing_unless_told_yes(installed):
    copy = Path("/root/site-v1")
    shutil.rmtree(copy)
    run(SETUP, input=ANSWERS.replace("yes\n", "y\n"), refusal="", cwd=installed)
    assert not copy.exists()


def test_setup_stops_before_a_machine_on_a_newer_release(installed):
    current = Path("/usr/local/lib/ccs/current")
    release = current.readlink()
    lib.swap(release.with_name("9"), current)
    try:
        newer = "127.0.0.1 runs site-v9, newer than site-v1."
        run(SETUP, input=ANSWERS, refusal=newer, cwd=installed)
    finally:
        lib.swap(release, current)


@pytest.fixture
def apt_log():
    """Stand in for apt-get; yield the log of its arguments."""
    log, apt = Path("/tmp/apt.log"), Path("/usr/local/sbin/apt-get")
    apt.write_text(f'#!/bin/sh\necho "$*" >>{log}\n')
    apt.chmod(0o755)
    yield log
    apt.unlink()
    log.unlink()


def test_setup_installs_security_fixes_when_told_to(installed, apt_log):
    answers = ANSWERS.replace("\n\ny\n", "\ny\ny\n")
    run(SETUP, input=answers, cwd=installed, timeout=600)
    assert "install -qq unattended-upgrades\n" in apt_log.read_text()


def test_setup_installs_a_time_service_where_none_is_installed(installed, apt_log):
    none = Path("/usr/local/sbin/dpkg-query")
    none.write_text("#!/bin/sh\n")
    none.chmod(0o755)
    try:
        run(SETUP, input=ANSWERS, cwd=installed, timeout=600)
    finally:
        none.unlink()
    assert "install -qq systemd-timesyncd\n" in apt_log.read_text()


def test_setup_holds_both_machines_and_keeps_their_files_by_default(installed):
    """A new list goes to both machines by hand, as the README says."""
    listed = installed / ADDRESS_LIST.name
    kept = listed.read_text()
    listed.write_text(f"{kept}# a newer list\n")
    try:
        answers = ANSWERS.replace("\n\ny\n", "\n\n\n")
        run(SETUP, input=answers, cwd=installed, timeout=600)
        assert HOLD.exists()
    finally:
        HOLD.unlink(missing_ok=True)
        listed.write_text(kept)
    assert ADDRESS_LIST.read_text() == kept


def test_setup_stops_before_a_machine_that_is_not_debian_13(installed):
    release, saved = Path("/etc/os-release"), Path("/etc/os-release.saved")
    release.rename(saved)
    release.write_text('ID=debian\nVERSION_ID="12"\n')
    try:
        reason = '127.0.0.1 runs debian12, not Debian 13. See "Set up"'
        run(SETUP, input=ANSWERS, refusal=reason, cwd=installed)
    finally:
        saved.replace(release)


def test_setup_names_the_readme_section_that_fixes_what_is_missing(installed, tmp_path):
    script = installed / SETUP
    missing = 'Missing release-signers.gpg here. See "Check the release"'
    run(script, refusal=missing, cwd=tmp_path)
    (tmp_path / "5").symlink_to(installed / "site-v1")
    unnamed = 'Unpack the release into a folder named site-vN. See "Check the release"'
    run("5/deploy/setup.sh", refusal=unnamed, cwd=tmp_path)
    login = 'Cannot log in to 127.0.0.2 as root. See "Set up" in site-v1/deploy'
    run(SETUP, input="127.0.0.2\n127.0.0.1\n\n\n\n", refusal=login, cwd=installed)
