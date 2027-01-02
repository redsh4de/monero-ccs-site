"""Under systemd: both roles installed, the pipeline, nginx and the monitor."""

import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import threading
import time
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path

import pytest

from shared import lib
from fake_tor import serve_socks
from fetching import Fetcher
from installing import CCS_BACK, PUSH_KEY, make_certificate, proposal
from monitoring import publish_merge_requests
from harness import TAIL, run, stand_in
from signing import ADDRESS_LIST, make_etc, publish, write_list
from web import CURL_HERE, SPARE, A, B, C, address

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
PATHS_AND_TIMERS = """ccs-collect.path ccs-monitor.timer ccs-fetch.path
    ccs-fetch.timer ccs-publish.path""".split()
PIPELINE = """ccs-collect.service ccs-push.service ccs-fetch.service
    ccs-publish.service""".split()
FUNDING = "proposals/example-funding.html"
MONITOR = Path("/var/lib/private/ccs-monitor")
SETUP = "site-v1/deploy/setup.sh"
ANSWERS = f"127.0.0.1\nlocalhost\n127.0.0.1\n{CCS_BACK}\n\nyes\n"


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
    ccs-publish would pass on the run that the install made.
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
    """Set up both servers' outside world, Tor, nginx and ssh."""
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
    write_list(ADDRESS_LIST, [A, B, C, SPARE], keys)
    config = f"GITLAB_API={host.api}\n"
    config += f"PROPOSALS_GIT=file://{ORIGIN}\n"
    (etc / "config").write_text(config)
    make_certificate()
    # a stand-in takes Tor's socket; masked, Tor cannot take it back
    systemctl("stop", "tor", "tor@default")
    systemctl("mask", "tor@default")
    Path("/run/tor").mkdir(exist_ok=True)
    serve_socks(Path("/run/tor/socks"))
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
    shutil.copytree(host.state / "download/site-v1", operator, dirs_exist_ok=True)
    run("tar", "-xf", operator / "ccs-site-v1.tar", "-C", operator / "site-v1")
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
    started_at_boot = [*PATHS_AND_TIMERS, "nginx", "tor"]
    enabled = systemctl("is-enabled", *started_at_boot).split()
    assert enabled == ["enabled"] * len(started_at_boot)


def wait_for(shown: str) -> None:
    """Wait until the funding page shows the text, for at most 60 s."""
    deadline = time.monotonic() + 60
    while shown not in get(FUNDING)[1] and time.monotonic() < deadline:
        time.sleep(0.5)
    assert shown in get(FUNDING)[1], journal(*PIPELINE)


@pytest.fixture(scope="module")
def pushed(installed) -> int:
    """Change ccs-back's JSON; return its time when the page shows A."""
    since = time.monotonic_ns() // 1000
    (CCS_BACK / "complete.json").touch()
    wait_for(A)
    return since


@pytest.fixture
def stalled(pushed) -> Iterator[None]:
    """Let GitLab take a fetch and never answer, and raise A's proposal to 7.25 XMR."""
    config, stages = Path("/etc/ccs/config"), CCS_BACK / "proposals.json"
    saved = config.read_text(), stages.read_text()
    rows = json.loads(saved[1])
    rows[0]["proposals"][0]["amount-funded"] = 7.25
    # a changed Ideas stage makes the fetch call GitLab
    rows.append({"stage": "Ideas", "proposals": [{"name": "new"}]})
    with socket.create_server(("127.0.0.1", 0)) as listener:
        gitlab = f"http://127.0.0.1:{listener.getsockname()[1]}/p.git"
        config.write_text(saved[0].replace(f"file://{ORIGIN}", gitlab))
        stages.write_text(json.dumps(rows))
        (CCS_BACK / "complete.json").touch()
        yield
        config.write_text(saved[0])
        stages.write_text(saved[1])
        systemctl("stop", "ccs-fetch.service")
    (CCS_BACK / "complete.json").touch()
    wait_for("Raised 1.5")


def test_amounts_change_and_every_box_closes_while_gitlab_stalls(stalled):
    wait_for("Raised 7.25")
    state = systemctl("show", "-P", "ActiveState", "ccs-fetch")
    assert state.strip() == "activating"
    signed = ADDRESS_LIST.read_bytes()
    ADDRESS_LIST.unlink()
    systemctl("restart", "ccs-publish")
    closed = get(FUNDING)[1]
    ADDRESS_LIST.write_bytes(signed)
    assert "monero:" not in closed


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
    assert set(os.listdir("/var/lib/ccs/in")) == {"open.json", "repo", "values"}


def test_the_backend_keeps_a_copy_of_the_pins(pushed):
    """The run that shows A pins it after the push, so the next push brings it back."""
    start("ccs-push.service")
    copies = list(Path("/var/lib/private/ccs-push").glob("values-*"))
    assert [f"pin example-funding {A}\n" in copy.read_text() for copy in copies] == [
        True
    ]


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


def test_nginx_starts_after_a_reboot_emptied_run(pushed):
    systemctl("stop", "nginx")
    shutil.rmtree("/run/nginx")
    run("systemd-tmpfiles", "--create", "--boot", "--prefix=/run/nginx")
    systemctl("start", "nginx")
    assert get("index.html")[0] == 200


def test_a_reload_serves_the_renewed_certificate_and_ends_no_request(pushed, tmp_path):
    shutil.move("/etc/ssl/ccs", tmp_path)
    make_certificate()
    with socket.create_connection(("127.0.0.1", 80)) as visitor:
        visitor.sendall(b"GET / HTTP/1.1\r\nHost: ccs.getmonero.org\r\n")
        systemctl("reload", "nginx")
        renewed = Path("/etc/ssl/ccs/fullchain.pem").read_text()
        deadline = time.monotonic() + 60
        while (served := ssl.get_server_certificate(("127.0.0.1", 443))) != renewed:
            assert time.monotonic() < deadline, served
        visitor.sendall(b"\r\n")
        assert visitor.recv(100).startswith(b"HTTP/1.1 301")


def test_log_rotations_signal_makes_nginx_start_a_new_log(installed):
    log = Path("/var/log/nginx/error.log")
    log.rename(log.with_name("error.log.1"))
    run("/etc/init.d/nginx", "rotate", env={"_SYSTEMCTL_SKIP_REDIRECT": "1"})
    deadline = time.monotonic() + 5
    while not log.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert log.exists(), "nginx opened no new error.log"


def test_a_power_cut_during_the_switch_ends_on_the_old_release(
    pushed, host, keys, tmp_path
):
    publish(host.state, 2, keys)
    sent = shutil.copytree(host.state / "download/site-v2", tmp_path / "site-v2")
    run("tar", "-xf", sent / "ccs-site-v2.tar", "-C", sent)
    halfway = tmp_path / "halfway"
    script = f"#!/bin/sh\ntouch {halfway}\nsleep 60\n"
    env = {**os.environ, "PATH": stand_in(tmp_path / "bin", "systemd-sysusers", script)}
    command = [sent / "deploy/install/install.py", "web", "site-v2"]
    install = subprocess.Popen(command, env=env, start_new_session=True)
    deadline = time.monotonic() + 60
    while not halfway.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    os.killpg(install.pid, signal.SIGKILL)
    install.wait()
    current = Path("/usr/local/lib/ccs/current")
    assert current.resolve().name == "2"
    assert systemctl("is-enabled", "ccs-undo").strip() == "enabled"
    start("ccs-undo")  # as the next boot does
    assert current.resolve().name == "1"
    assert get("status.json")[1].startswith('{"release": 1')
    assert not Path("/etc/systemd/system/ccs-undo.service").exists()


def pins() -> list[str]:
    values = Path("/var/lib/ccs/state/values").read_text().splitlines()
    return [line for line in values if line.startswith("pin ")]


def test_visitors_keep_their_pages_through_an_upgrade_and_the_way_back(
    pushed, host, keys, tmp_path
):
    """One visitor loads the home page all along, and one never ends a request."""
    for unit in ("ccs-fetch.service", "ccs-publish.service"):
        start(unit)
    with open("/var/lib/ccs/state/values", "a") as values:
        values.write(f"pin example-old {SPARE}\n")
    publish(host.state, 3, keys)
    sent = shutil.copytree(host.state / "download/site-v3", tmp_path / "site-v3")
    run("tar", "-xf", sent / "ccs-site-v3.tar", "-C", sent)
    home, pinned, loads = get("index.html")[1], pins(), []
    upgraded = threading.Event()

    def visit() -> None:
        load = [*CURL_HERE, "https://ccs.getmonero.org/"]
        ended = False
        while not ended:
            ended = upgraded.wait(0.1)
            page = subprocess.run(load, capture_output=True, text=True).stdout
            loads.append((time.monotonic(), page))

    visitor = threading.Thread(target=visit)
    with socket.create_connection(("127.0.0.1", 80)) as slow:
        slow.sendall(b"GET / HTTP/1.1\r\n")
        visitor.start()
        try:
            run(sent / "deploy/install/install.py", "web", "site-v3")
            assert get("status.json")[1].startswith('{"release": 3')
            installed = "/usr/local/lib/ccs/current/deploy/install/install.py"
            run(installed, "web", "site-v1")
        finally:
            upgraded.set()
            visitor.join()
    assert {page for _, page in loads} <= {home, ""}
    both = pairwise(loads)
    gone = sum(end - start for (start, a), (end, b) in both if not (a and b))
    assert gone <= 5
    assert pinned and pins() == pinned
    assert get("status.json")[1].startswith('{"release": 1')


@pytest.fixture(scope="module")
def monitored(pushed) -> None:
    """Run the monitor once, under its unit."""
    trusted = "/usr/local/share/ca-certificates/ccs-test.crt"
    shutil.copy("/etc/ssl/ccs/fullchain.pem", trusted)
    run("update-ca-certificates")
    start("ccs-monitor.service")


def test_a_monitor_run_under_its_unit_finds_nothing_wrong(monitored):
    alerts = Path("/run/private/ccs-monitor/alerts")
    assert alerts.is_dir()
    assert {path.name: path.read_text() for path in alerts.glob("[!.]*")} == {}


def test_the_monitor_renders_the_site_inside_its_view(monitored):
    assert A in text(MONITOR / "expected" / FUNDING)


def test_the_monitors_view_shows_ccs_backs_json_and_hides_wallets_and_sockets(
    installed,
):
    wallet = Path("/srv/wallet.keys")
    wallet.write_text("")
    wallet.chmod(0o644)
    units = Path("/run/systemd/system")
    seen = Path("/run/ccs-view-test.out")
    script = (
        f"find /run -type s 2>/dev/null; ls -A /srv && cat {CCS_BACK}/proposals.json"
    )
    (units / "ccs-view-test.service").write_text(
        f"[Service]\nType=oneshot\nDynamicUser=yes\nStandardOutput=file:{seen}\n"
        f"ExecStart=/bin/sh -c '{script}'\n"
    )
    (units / "ccs-view-test.service.d").mkdir()
    view = "/etc/systemd/system/ccs-monitor.service.d/view.conf"
    shutil.copy(view, units / "ccs-view-test.service.d")
    systemctl("daemon-reload")
    start("ccs-view-test.service")
    shown = "/run/tor/socks\nccs-back\n" + (CCS_BACK / "proposals.json").read_text()
    assert seen.read_text() == shown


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
        "ccs-publish.service",
        "ccs-collect.service",
        "ccs-push.service",
    ],
)
def test_no_burst_hits_a_start_limit(installed, service):
    """A sixth start within 10 s would be refused, and stop a path unit for good."""
    assert systemctl("show", "-P", "StartLimitIntervalUSec", service) == "0\n"


def test_a_page_made_to_fill_the_monitors_memory_still_alerts(monitored):
    dropin = Path("/run/systemd/system/ccs-monitor.service.d/swap.conf")
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text("[Service]\nMemorySwapMax=0\n")
    systemctl("daemon-reload")
    home = Path("/var/lib/ccs/live/index.html").resolve()
    kept = home.read_bytes()
    page = f"<p>{address(0xE0)}</p>\N{GRINNING FACE}".encode()
    home.write_bytes(page.ljust(10_485_000, b"\xff"))
    start("ccs-monitor.service")
    home.write_bytes(kept)
    assert "(wrong-address)" in journal("ccs-monitor.service")


@pytest.mark.parametrize("size", [10_000_000, 50_000_000])
def test_a_status_json_up_to_any_size_ends_in_an_alert(monitored, size):
    """Parsing JSON of many empty objects takes 35 times its size in memory."""
    alerts = Path("/run/private/ccs-monitor/alerts")
    item = b'{"":{}},'
    body = b'{"merge_requests":[' + item * ((size - 30) // len(item)) + b"{}]}"
    Path("/var/lib/ccs/live/status.json").resolve().write_bytes(body)
    (alerts / "status").write_text(f"{int(time.time()) - 700} 0 -\n")
    owner = alerts.stat()
    os.chown(alerts / "status", owner.st_uid, owner.st_gid)
    subprocess.run(["systemctl", "start", "ccs-monitor.service"], timeout=600)
    invocation = systemctl("show", "-P", "InvocationID", "ccs-monitor.service")
    log = run("journalctl", "-q", f"_SYSTEMD_INVOCATION_ID={invocation.strip()}")
    assert "(status)" in log.stdout


def test_no_page_the_monitor_downloads_can_fill_the_disk(installed):
    """curl's --max-filesize counts the bytes it receives, not those it writes."""
    limit = systemctl("show", "-P", "LimitFSIZE", "ccs-monitor.service")
    assert int(limit) == 10 * 1024**2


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


def test_setup_lends_neither_machine_the_operators_agent(installed, tmp_path):
    """With it, root on one machine could log in to the other."""
    config, rc = Path("/root/.ssh/config"), Path("/root/.ssh/rc")
    seen = tmp_path / "seen"
    config.write_text("ForwardAgent yes\n")
    rc.write_text(f'echo "agent: $SSH_AUTH_SOCK" >>{seen}\n')
    answers = ANSWERS.replace("yes\n", "y\n")
    try:
        run("ssh-agent", SETUP, input=answers, refusal="", cwd=installed)
    finally:
        config.unlink()
        rc.unlink()
    assert set(seen.read_text().splitlines()) == {"agent: "}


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
    answers = ANSWERS.replace("\n\nyes\n", "\ny\nyes\n")
    run(SETUP, input=answers, cwd=installed, timeout=600)
    assert "install -qq python3 unattended-upgrades\n" in apt_log.read_text()
    daily = Path("/etc/apt/apt.conf.d/20auto-upgrades").read_text()
    assert 'APT::Periodic::Unattended-Upgrade "1";' in daily


def test_setup_installs_a_time_service_where_none_is_installed(installed, apt_log):
    none = Path("/usr/local/sbin/dpkg-query")
    none.write_text("#!/bin/sh\n")
    none.chmod(0o755)
    try:
        run(SETUP, input=ANSWERS, cwd=installed, timeout=600)
    finally:
        none.unlink()
    assert "install -qq python3 systemd-timesyncd\n" in apt_log.read_text()


def test_setup_keeps_the_files_that_a_machine_already_has(installed):
    """A new list goes to both machines by hand, as the README says."""
    listed = installed / ADDRESS_LIST.name
    kept = listed.read_text()
    listed.write_text(f"{kept}# a newer list\n")
    try:
        run(SETUP, input=ANSWERS, cwd=installed, timeout=600)
    finally:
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
    shutil.copytree(installed, tmp_path, dirs_exist_ok=True)
    for name in ("addresses.txt", "ccs-site-v1.tar"):
        (tmp_path / name).rename(tmp_path / "kept")
        run(script, refusal=f"Missing {name} here.", cwd=tmp_path)
        (tmp_path / "kept").rename(tmp_path / name)
    (tmp_path / "5").symlink_to(installed / "site-v1")
    unnamed = 'Unpack the release into a folder named site-vN. See "Check the release"'
    run("5/deploy/setup.sh", refusal=unnamed, cwd=tmp_path)
    login = 'Cannot log in to 127.0.0.2 as root. See "Set up" in site-v1/deploy'
    run(SETUP, input="127.0.0.2\n127.0.0.1\n\n\n", refusal=login, cwd=installed)
