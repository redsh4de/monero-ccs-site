"""install.py: both roles, the push, upgrades, and the releases it refuses."""

import filecmp
import os
import pty
import re
import select
import shutil
import time
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from installing import (
    CCS_BACK,
    LIB,
    PUSH_KEY,
    SYSTEMCTL_LOG,
    Machine,
    host_key,
    make_certificate,
    push_key,
    values,
)
from harness import DEPLOY, REPO, replaced, run, stand_in
from signing import publish
from web import lay_out

USAGE = "  install.py backend site-vN"


def test_a_release_lists_every_package_of_the_render_image():
    image = (REPO / "dev/Containerfile.render").read_text()
    packages = re.findall(r"python3-[a-z0-9-]+", image)
    assert packages
    listed = (DEPLOY / "install/packages").read_text().split()
    assert [name for name in packages if name not in listed] == []


BACKEND = ("backend", "site-v1", "127.0.0.1", CCS_BACK, host_key())
PUSHED = Path("/var/lib/ccs/in/values")
SSHD_CONFIG = Path("/etc/ssh/sshd_config.d")


def ownership(path: Path) -> str:
    """Return a file's owner and mode, such as "root 600"."""
    return f"{path.owner()} {path.stat().st_mode & 0o777:o}"


@pytest.fixture(scope="module")
def machine(tmp_path_factory, keys):
    """Return the machine with nothing installed and keys-only sshd, as "fresh"."""
    machine = Machine(tmp_path_factory.mktemp("machine"), keys)
    (SSHD_CONFIG / "50-admin.conf").write_text("PasswordAuthentication no\n")
    machine.save("fresh")
    yield machine
    machine.stop()


@pytest.fixture(scope="module")
def backend_install(machine) -> CompletedProcess[str]:
    """Return the backend's first install, of release 1, saved as "backend"."""
    machine.restore("fresh")
    result = machine.install(*BACKEND, first=True)
    machine.save("backend")
    return result


@pytest.fixture(scope="module")
def web_install(machine, backend_install) -> None:
    """Install the web server from release 1, add content and release 2, save "web"."""
    machine.restore("backend")
    machine.install("web", "site-v1", "127.0.0.1", push_key(), first=True)
    lay_out(Path("/var/lib/ccs"))
    PUSHED.write_text(values())
    machine.publish(2)
    machine.save("web")


@pytest.fixture(scope="module")
def upgrade(machine, web_install) -> None:
    """Upgrade the web server to release 2, saved as "upgraded"."""
    machine.restore("web")
    machine.install("web", "site-v2")
    machine.save("upgraded")


@pytest.fixture
def fresh(machine) -> Machine:
    return machine.restore("fresh")


@pytest.fixture
def installed_backend(machine, backend_install) -> Machine:
    return machine.restore("backend")


@pytest.fixture
def installed_web(machine, web_install) -> Machine:
    return machine.restore("web")


@pytest.fixture
def upgraded(machine, upgrade) -> Machine:
    return machine.restore("upgraded")


def test_without_the_release_signers_keyring_nothing_is_installed(fresh):
    Path("/etc/ccs/release-signers.gpg").unlink()
    reason = "put the release signers' keyring in /etc/ccs/release-signers.gpg first"
    fresh.install(*BACKEND, refusal=reason, first=True)
    assert not LIB.exists()


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("backend", "v1", *BACKEND[2:]), id="a tag that is not site-vN"),
        pytest.param(("both", *BACKEND[1:]), id="an unknown role"),
        pytest.param(
            ("backend", "site-v1", "127.0.0.1 x", *BACKEND[3:]),
            id="a web host with a second word",
        ),
        pytest.param(
            (*BACKEND[:3], "storage|x", BACKEND[4]),
            id="a ccs-back folder that is not a plain path",
        ),
        pytest.param(BACKEND[:4], id="no host key"),
        pytest.param(("web", "site-v1"), id="a first web install without its key"),
        pytest.param((*BACKEND, "x"), id="an extra word"),
    ],
)
def test_a_malformed_command_is_refused_with_the_usage(fresh, args):
    fresh.install(*args, refusal=USAGE, first=True)
    assert not LIB.exists()


def test_the_backend_stops_for_its_settings_before_it_installs(fresh):
    fresh.install("backend", "site-v1", refusal=USAGE, first=True)
    assert not LIB.exists()
    config = Path("/etc/ccs/config")
    assert config.read_text() == ""
    assert ownership(config) == "root 600"


@pytest.mark.parametrize(
    "line",
    [
        pytest.param('SITE="https://x.org"', id="quotes, which systemd strips"),
        pytest.param("  SITE=https://x.org", id="an indent, which systemd skips"),
        pytest.param("SITE=x\fWEB_HOST=y", id="a form feed, where systemd splits not"),
    ],
)
def test_a_config_line_systemd_reads_otherwise_is_refused(fresh, line):
    """install.py and the services would read two different configs."""
    Path("/etc/ccs/config").write_text(f"{line}\n")
    fresh.install(*BACKEND, refusal=f"with no quotes: {line!r}", first=True)


def test_a_setting_from_the_config_is_checked_as_its_argument_is(fresh):
    Path("/etc/ccs/config").write_text("WEB_HOST=127.0.0.1\nCCS_BACK=srv/ccs-back\n")
    Path("/etc/ccs/known_hosts").write_text(f"web {host_key()}\n")
    reason = "CCS_BACK is missing or malformed: 'srv/ccs-back'"
    fresh.install("backend", "site-v1", refusal=reason, first=True)


def test_the_backend_adds_a_setting_its_config_lacks(fresh):
    Path("/etc/ccs/config").write_text("SITE=https://staging.example\n")
    fresh.install(*BACKEND, first=True)
    assert "WEB_HOST=127.0.0.1" in Path("/etc/ccs/config").read_text().splitlines()


def test_a_ccs_back_folder_that_is_missing_is_refused(fresh):
    for folder in ("/srv/nowhere", "/srv"):
        reason = f"no {folder}/complete.json: is ccs-back here?"
        fresh.install(*BACKEND[:3], folder, BACKEND[4], refusal=reason, first=True)


@pytest.mark.parametrize("hidden", ["/home", "/root"])
def test_a_ccs_back_folder_the_services_cannot_see_is_refused(fresh, tmp_path, hidden):
    folder = tmp_path / "ccs-back"
    folder.symlink_to(hidden)
    reason = "move ccs-back out of /home and /root"
    fresh.install(*BACKEND[:3], folder, BACKEND[4], refusal=reason, first=True)


def test_ccs_backs_json_that_others_cannot_read_is_refused(fresh):
    unreadable = CCS_BACK / "proposals.json"
    unreadable.touch(mode=0o600)
    reason = f"make ccs-back's files readable by all users: {unreadable}"
    fresh.install(*BACKEND, refusal=reason, first=True)


def test_a_folder_above_ccs_backs_that_others_cannot_enter_is_refused(fresh):
    CCS_BACK.parent.chmod(0o750)
    reason = f"make ccs-back's files readable by all users: {CCS_BACK.parent}"
    fresh.install(*BACKEND, refusal=reason, first=True)


UNITS = Path("/etc/systemd/system")


def differing(installed: dict[Path, Path]) -> list[str]:
    """Return each installed file whose bytes differ from its source's."""
    return [
        str(path)
        for path, source in installed.items()
        if not filecmp.cmp(path, source, shallow=False)
    ]


def test_the_backend_writes_both_settings_to_its_config(
    installed_backend,
):
    config = Path("/etc/ccs/config").read_text()
    assert "WEB_HOST=127.0.0.1" in config.splitlines()
    assert f"CCS_BACK={CCS_BACK}" in config.splitlines()


def test_the_heartbeat_url_file_starts_empty_and_root_only(installed_backend):
    heartbeat_url = Path("/etc/ccs/heartbeat_url")
    assert (ownership(heartbeat_url), heartbeat_url.read_text()) == ("root 600", "")


def test_the_alert_url_file_starts_empty_and_root_only_and_the_install_says_so(
    installed_backend, backend_install
):
    alert_url = Path("/etc/ccs/alert_url")
    assert (ownership(alert_url), alert_url.read_text()) == ("root 600", "")
    said = "/etc/ccs/alert_url is empty, so no alert reaches anyone yet."
    assert said in backend_install.stdout.splitlines()


def test_a_release_installed_under_a_strict_umask_is_readable_by_the_services(
    installed_backend,
):
    assert installed_backend.installed() == str(LIB / "releases/1")
    expected = {
        LIB / "releases": "root 755",
        LIB / "releases/1": "root 755",
        LIB / "releases/1/deploy/web/publish.py": "root 755",
        Path("/etc/ccs/known_hosts"): "root 644",
    }
    assert {path: ownership(path) for path in expected} == expected


def test_the_push_key_stays_root_only(installed_backend):
    assert ownership(PUSH_KEY) == "root 600"


def test_the_keyrings_are_made_readable_by_the_services(installed_backend):
    names = ("release-signers.gpg", "address-signers.gpg")
    expected = {Path("/etc/ccs", name): "root 644" for name in names}
    assert {path: ownership(path) for path in expected} == expected


def test_a_new_web_host_and_its_key_replace_the_known_host(installed_backend):
    installed_backend.install("backend", "site-v1", "127.0.0.2", CCS_BACK, host_key())
    known_hosts = Path("/etc/ccs/known_hosts").read_text()
    assert known_hosts == f"web {host_key()}\n"


def test_a_host_key_with_a_second_line_is_refused(installed_backend):
    """Such a line could mark any key as a certificate authority for any host."""
    key = f"{host_key()}\n@cert-authority * {host_key()}"
    args = ("backend", "site-v1", "127.0.0.1", CCS_BACK, key)
    installed_backend.install(*args, refusal="the host key must be one line")


def test_the_backends_alert_goes_only_through_the_monitors_proxy(
    installed_backend, server, tmp_path
):
    """No Tor runs here, so an alert that arrives went around it."""
    shutil.copy(server.credentials / "alert_url", "/etc/ccs/alert_url")
    log = tmp_path / "proxy"
    script = f'#!/bin/sh\necho "$ALL_PROXY" >>{log}\nexec /usr/bin/curl "$@"\n'
    path = stand_in(tmp_path, "curl", script)
    operators = {"NO_PROXY": "*", "http_proxy": server.url}
    install = installed_backend.install("backend", "site-v1", PATH=path, **operators)
    assert server.alerts() == []
    assert "The install's alert didn't arrive" in install.stdout
    monitor = (DEPLOY / "backend/ccs-monitor.service").read_text()
    assert f"\nEnvironment=ALL_PROXY={log.read_text()}" in monitor


def test_the_values_path_watches_the_json_that_ccs_back_writes_last(installed_backend):
    expected = f"[Path]\nPathChanged=\nPathChanged={CCS_BACK}/complete.json\n"
    assert (UNITS / "ccs-collect.path.d/path.conf").read_text() == expected


def test_the_backend_units_are_installed_each_service_with_the_sandbox(
    installed_backend,
):
    deploy = LIB / "releases/1/deploy"
    units = ["ccs-collect.service", "ccs-collect.path", "ccs-push.service"]
    units += ["ccs-monitor.service", "ccs-monitor.timer"]
    installed = {UNITS / unit: deploy / "backend" / unit for unit in units}
    for service in ("ccs-collect", "ccs-push", "ccs-monitor"):
        installed[UNITS / f"{service}.service.d/sandbox.conf"] = (
            deploy / "install/sandbox.conf"
        )
    assert differing(installed) == []


AUTHORIZED_KEYS = Path("/home/ccs-fetch/.ssh/authorized_keys")
PASSWORDS = (
    "sshd may take passwords: turn PasswordAuthentication and"
    " KbdInteractiveAuthentication off in /etc/ssh/sshd_config.d/, reload ssh,"
    " then run this again"
)


@pytest.mark.parametrize("role", ["backend", "web"])
def test_an_sshd_that_takes_passwords_stops_either_install(installed_backend, role):
    (SSHD_CONFIG / "50-admin.conf").unlink()
    web = ("web", "site-v1", "127.0.0.1", push_key())
    installed_backend.install(
        *(BACKEND if role == "backend" else web), refusal=PASSWORDS
    )


def test_the_web_install_leaves_sshds_config_as_it_was(installed_web):
    assert os.listdir(SSHD_CONFIG) == ["50-admin.conf"]


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            "KbdInteractiveAuthentication yes\n"
            "AuthenticationMethods publickey,keyboard-interactive\n",
            id="a key and a second factor",
        ),
        pytest.param(
            "AuthenticationMethods publickey password\n",
            id="both password methods off",
        ),
    ],
)
def test_an_sshd_that_takes_only_keys_passes_the_web_install(installed_web, config):
    (SSHD_CONFIG / "40-totp.conf").write_text(config)
    installed_web.install("web", "site-v1")


@pytest.mark.parametrize(
    "config, reason",
    [
        pytest.param(
            "PasswordAuthentication yes\nAuthenticationMethods publickey password\n",
            PASSWORDS,
            id="a method list without a key",
        ),
        pytest.param(
            "KbdInteractiveAuthentication yes\n",
            PASSWORDS,
            id="keyboard-interactive, which takes passwords through PAM",
        ),
        pytest.param("NoSuchOption yes\n", "NoSuchOption", id="a config sshd refuses"),
    ],
)
def test_an_sshd_that_may_take_passwords_stops_the_web_install(
    installed_web, config, reason
):
    (SSHD_CONFIG / "40-totp.conf").write_text(config)
    installed_web.install("web", "site-v1", refusal=reason)


def test_the_web_users_are_made_as_sysusers_conf_declares(installed_web):
    shell = run("getent", "passwd", "ccs-fetch").stdout.strip().split(":")[6]
    assert shell == "/bin/sh"
    password = run("getent", "shadow", "ccs-fetch").stdout.split(":")[1]
    assert password == "*", "sshd without PAM refuses the key of a locked account"
    expiry = run("getent", "shadow", "ccs-publish").stdout.split(":")[7]
    assert expiry != "", "ccs-publish's account has no expiry date, so it is not locked"


def test_apt_shows_only_its_errors_and_asks_no_questions(installed_web, tmp_path):
    script = '#!/bin/sh\necho progress\necho "asks $DEBIAN_FRONTEND" >&2\n'
    path = stand_in(tmp_path, "apt-get", script)
    said = installed_web.install("web", "site-v1", PATH=path)
    assert "progress" not in said.stdout and "asks noninteractive" in said.stderr


def test_the_web_folders_are_made_and_a_changed_mode_is_put_back(installed_web):
    ccs = Path("/var/lib/ccs")
    expected = {
        ccs: "ccs-publish 755",
        ccs / "in": "ccs-fetch 755",
        ccs / "fetch": "ccs-fetch 755",
        Path("/home/ccs-fetch"): "root 755",
        Path("/home/ccs-fetch/.ssh"): "root 755",
    }
    assert {path: ownership(path) for path in expected} == expected
    assert Path("/var/lib/systemd/linger/ccs-fetch").exists()
    (ccs / "in").chmod(0o700)
    run("systemd-tmpfiles", "--create", "/etc/tmpfiles.d/ccs-web.conf")
    assert ownership(ccs / "in") == "ccs-fetch 755"


def test_authorized_keys_is_roots_and_holds_only_the_backends_key(installed_web):
    assert ownership(AUTHORIZED_KEYS) == "root 644"
    command = (
        "cd /var/lib/ccs/in && rm -f values.new && head -c 1000001 >values.new"
        " && chmod 644 values.new && mv values.new values"
        " && { cat ../state/values || true; }"
    )
    line = f'restrict,from="127.0.0.1",command="{command}" {push_key()}\n'
    assert AUTHORIZED_KEYS.read_text() == line


def test_the_web_units_and_nginx_site_are_installed_each_service_with_the_sandbox(
    installed_web,
):
    deploy = LIB / "releases/1/deploy"
    units = ["ccs-fetch.service", "ccs-fetch.path", "ccs-fetch.timer"]
    units += ["ccs-publish.service"]
    installed = {UNITS / unit: deploy / "web" / unit for unit in units}
    for service in ("ccs-fetch", "ccs-publish"):
        installed[UNITS / f"{service}.service.d/sandbox.conf"] = (
            deploy / "install/sandbox.conf"
        )
    installed[Path("/etc/nginx/sites-enabled/ccs.conf")] = deploy / "web/nginx.conf"
    nginx_sandbox = UNITS / "nginx.service.d/ccs-sandbox.conf"
    installed[nginx_sandbox] = deploy / "web/nginx-sandbox.conf"
    assert differing(installed) == []
    assert os.listdir("/etc/nginx/sites-enabled") == ["ccs.conf"]


def test_a_push_from_the_backend_replaces_the_values(installed_web):
    PUSHED.unlink()
    text = values()
    installed_web.push(text)
    assert PUSHED.read_text() == text
    assert ownership(PUSHED) == "ccs-fetch 644"


def test_the_push_key_runs_nothing_but_the_values_write(installed_web):
    assert "root:" not in installed_web.push("", "cat", "/etc/passwd").stdout


def test_the_push_key_works_only_from_the_backends_address(installed_web):
    logged = installed_web.sshd_log.read_text()
    installed_web.push("pushed\n", source="127.0.0.2", refusal="Permission denied")
    refusal = installed_web.sshd_log.read_text().removeprefix(logged)
    assert "with correct key but not from a permitted host" in refusal
    assert PUSHED.read_text() == installed_web.saved("web", PUSHED)
    installed_web.install("web", "site-v1", "127.0.0.2", push_key())
    installed_web.push(values(), source="127.0.0.2")
    installed_web.push("pushed\n", refusal="Permission denied")


@pytest.mark.parametrize(
    "address, key, reason",
    [
        pytest.param(
            "127.0.0.1",
            'ssh-ed25519 AAAA" evil',
            "the push key must be one line",
            id="a key with a quote",
        ),
        pytest.param(
            "127.0.0.1",
            "{key}\n{key}",
            "the push key must be one line",
            id="a key with a second line",
        ),
        pytest.param("1.2.3.4 x", "{key}", USAGE, id="an address with a space"),
        pytest.param(
            "127.0.0.1\n10.0.0.1", "{key}", USAGE, id="an address with a second line"
        ),
        pytest.param(
            "backend.example",
            "{key}",
            USAGE,
            id="a host name, which sshd's from= never matches",
        ),
    ],
)
def test_a_malformed_push_key_or_address_is_refused(
    installed_web, address, key, reason
):
    key = key.format(key=push_key())
    installed_web.install("web", "site-v1", address, key, refusal=reason)
    assert AUTHORIZED_KEYS.read_text() == installed_web.saved("web", AUTHORIZED_KEYS)


def test_an_upgrade_is_announced_on_the_alert_channel(installed_web, server):
    shutil.copy(server.credentials / "alert_url", "/etc/ccs/alert_url")
    result = installed_web.install("web", "site-v2")
    assert server.alerts() == ["ccs install: site-v2, web role"]
    assert "The alert channel has the install." in result.stdout.splitlines()


def test_an_upgrade_leaves_two_releases_and_no_partial_one(upgraded):
    assert upgraded.installed() == str(LIB / "releases/2")
    assert upgraded.served() == 2
    assert sorted(os.listdir(LIB / "releases")) == ["1", "2"]
    assert list(LIB.glob("tmp.*")) == []
    assert AUTHORIZED_KEYS.read_text() == upgraded.saved("web", AUTHORIZED_KEYS)


def test_the_backend_upgrade_keeps_the_push_key(upgraded):
    upgraded.install("backend", "site-v2")
    assert push_key() == upgraded.saved("upgraded", Path(f"{PUSH_KEY}.pub")).strip()


def test_installing_the_installed_release_again_changes_nothing(upgraded):
    upgraded.install("web", "site-v2")
    assert upgraded.installed() == str(LIB / "releases/2")
    assert sorted(os.listdir(LIB / "releases")) == ["1", "2"]


def unrenderable(tree: Path) -> None:
    """Make the proposal template fail to render, mark three deploy files, add a unit."""
    template = tree / "dist/templates/proposal.html"
    template.write_text(replaced(template.read_text(), "it.title", "it.nope"))
    for name in ("web/ccs-fetch.service", "install/sandbox.conf", "web/nginx.conf"):
        with open(tree / "deploy" / name, "a") as file:
            file.write("# a release that fails to render\n")
    (tree / "deploy/web/ccs-extra.timer").write_text("[Timer]\nOnCalendar=daily\n")


def test_a_release_that_fails_to_render_is_refused_and_the_old_one_comes_back(
    upgraded,
):
    upgraded.publish(3, edit=unrenderable)
    SYSTEMCTL_LOG.write_text("")
    key = AUTHORIZED_KEYS.read_text()
    reason = "site-v3 failed to render, or nginx refused its site"
    upgraded.install("web", "site-v3", "127.0.0.2", push_key(), refusal=reason)
    assert reason in Path("/var/log/ccs-install.log").read_text()
    assert upgraded.installed() == str(LIB / "releases/2")
    assert not (LIB / "releases/3").exists()
    assert upgraded.served() == 2
    assert AUTHORIZED_KEYS.read_text() == key
    assert not (UNITS / "ccs-extra.timer").exists()
    assert not (UNITS / "ccs-undo.service").exists()
    assert "disable --now -- ccs-extra.timer" in SYSTEMCTL_LOG.read_text()
    deploy = LIB / "releases/2/deploy"
    installed = {
        UNITS / "ccs-fetch.service": deploy / "web/ccs-fetch.service",
        UNITS / "ccs-fetch.service.d/sandbox.conf": deploy / "install/sandbox.conf",
        Path("/etc/nginx/sites-enabled/ccs.conf"): deploy / "web/nginx.conf",
    }
    assert differing(installed) == []


def test_a_failed_backend_upgrade_brings_back_its_config_and_known_host(
    upgraded, tmp_path
):
    """The switch fails after it writes both, as it writes a drop-in; the undo works."""
    upgraded.publish(11)
    files = [Path("/etc/ccs/config"), Path("/etc/ccs/known_hosts")]
    kept = {path: path.read_text() for path in files}
    install = '#!/bin/sh\ncase "$*" in *.path.d) rm "$0"; exit 1 ;; esac\n'
    path = stand_in(tmp_path, "install", install + 'exec /usr/bin/install "$@"\n')
    other = shutil.copytree(CCS_BACK, f"{CCS_BACK}/other")
    args = ("backend", "site-v11", "192.0.2.1", other, host_key())
    upgraded.install(*args, refusal="Back on release 2", PATH=path)
    assert upgraded.installed() == str(LIB / "releases/2")
    assert {path: path.read_text() for path in kept} == kept
    watched = (UNITS / "ccs-collect.path.d/path.conf").read_text()
    assert f"PathChanged={CCS_BACK}/complete.json\n" in watched


def test_a_failed_switch_back_keeps_the_release_it_switched_to(upgraded):
    (LIB / "releases/1/deploy/web/tmpfiles.conf").unlink()
    # as on a web server alone
    Path("/etc/ccs/known_hosts").unlink()
    upgraded.install("web", "site-v1", refusal="Back on release 2")
    assert upgraded.installed() == str(LIB / "releases/2")
    assert sorted(os.listdir(LIB / "releases")) == ["1", "2"]


def test_a_failed_reinstall_keeps_the_release_it_fetched_again(upgraded, tmp_path):
    shutil.rmtree(LIB / "releases/2")
    path = stand_in(tmp_path, "systemd-sysusers", '#!/bin/sh\nrm "$0"\nexit 1\n')
    reason = "Back on release 2"
    upgraded.install("web", "site-v2", refusal=reason, first=True, PATH=path)
    assert (LIB / "releases/2/deploy/install/install.py").exists()


def hang_up(machine: Machine, tmp_path: Path, tag: str) -> int:
    """Return the exit code of an install whose SSH session drops mid-switch."""
    switching = tmp_path / "switching"
    sysusers = f"#!/bin/sh\ntouch {switching}\nsleep 2\n"
    env = {**os.environ, "PATH": stand_in(tmp_path, "systemd-sysusers", sysusers)}
    script = str(machine.send(tag))
    pid, terminal = pty.fork()
    if pid == 0:
        os.execve(script, [script, "web", tag], env)
    deadline = time.monotonic() + 120
    while not switching.exists() and time.monotonic() < deadline:
        if select.select([terminal], [], [], 0.1)[0]:
            os.read(terminal, 4096)
    os.close(terminal)
    while time.monotonic() < deadline:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return os.waitstatus_to_exitcode(status)
        time.sleep(0.1)
    run("kill", "-9", str(pid))
    raise TimeoutError(f"the install of {tag} still runs")


def test_a_hangup_during_a_switch_that_works_still_ends_the_install(upgraded, tmp_path):
    upgraded.publish(14)
    assert hang_up(upgraded, tmp_path, "site-v14") == 0
    assert sorted(os.listdir(LIB / "releases")) == ["14", "2"]
    said = "/etc/ccs/alert_url is empty, so no alert reaches anyone yet."
    assert said in Path("/var/log/ccs-install.log").read_text()


def test_either_release_ends_an_install_that_a_power_cut_stopped(upgraded, tmp_path):
    """The power goes as the switch installs the units, after it moved current."""

    def mark(tree: Path) -> None:
        with open(tree / "deploy/web/ccs-fetch.service", "a") as unit:
            unit.write("# release 16\n")

    upgraded.publish(16, edit=mark)
    cut = '#!/bin/sh\n[ "$1" = -d ] || { kill -KILL "$PPID"; exit; }\n'
    path = stand_in(tmp_path, "install", cut + 'exec /usr/bin/install "$@"\n')
    for version in (2, 16):
        for _ in range(2):
            upgraded.install("web", "site-v16", refusal="", PATH=path)
        assert "web site-v2\n" in (UNITS / "ccs-undo.service").read_text()
        assert upgraded.installed() == str(LIB / "releases/16")
        upgraded.install("web", f"site-v{version}")
        assert upgraded.installed() == str(LIB / f"releases/{version}")
        assert upgraded.served() == version
        source = LIB / f"releases/{version}/deploy/web/ccs-fetch.service"
        assert differing({UNITS / "ccs-fetch.service": source}) == []
        assert not (UNITS / "ccs-undo.service").exists()


def test_a_second_install_is_refused_while_one_runs(upgraded, tmp_path):
    """The first install starts the second in the middle of its switch."""
    said = tmp_path / "said"
    second = (
        f"PATH={os.environ['PATH']} {DEPLOY}/install/install.py web site-v2 2>{said}"
    )
    path = stand_in(tmp_path, "systemd-sysusers", f"#!/bin/sh\n! {second}\n")
    upgraded.install("web", "site-v2", PATH=path)
    assert "another install is running" in said.read_text()


def test_a_signal_during_the_switch_does_not_stop_it(upgraded, tmp_path):
    upgraded.publish(15)
    path = stand_in(tmp_path, "systemd-sysusers", '#!/bin/sh\nkill -QUIT "$PPID"\n')
    upgraded.install("web", "site-v15", PATH=path)
    assert upgraded.installed() == str(LIB / "releases/15")


def test_an_undo_stops_only_the_units_that_were_installed(upgraded, tmp_path):
    """The switch fails as it installs the new release's units."""
    upgraded.publish(17, edit=unrenderable)
    install = '#!/bin/sh\ncase "$*" in *ccs-extra*) exit 1 ;; esac\n'
    path = stand_in(tmp_path, "install", install + 'exec /usr/bin/install "$@"\n')
    SYSTEMCTL_LOG.write_text("")
    upgraded.install("web", "site-v17", refusal="Back on release 2", PATH=path)
    assert "ccs-extra.timer" not in SYSTEMCTL_LOG.read_text()


def test_an_upgrade_installs_the_packages_that_the_new_release_lists(
    upgraded, tmp_path
):
    def add(tree: Path) -> None:
        with open(tree / "deploy/web/packages", "a") as packages:
            packages.write("new-package  # a comment, which apt never sees\n")

    upgraded.publish(40, edit=add)
    never = '#!/bin/sh\ncase "$*" in *new-package*) exit 100 ;; esac\n'
    path = stand_in(tmp_path / "never", "apt-get", never)
    upgraded.install("web", "site-v40", refusal="exit status 100", PATH=path)
    assert sorted(os.listdir(LIB / "releases")) == ["1", "2"]
    asked = tmp_path / "asked"
    log = f'#!/bin/sh\ncase "$*" in *#*) exit 100 ;; *new-package*) touch {asked} ;; esac\n'
    path = stand_in(tmp_path / "found", "apt-get", log)
    upgraded.install("web", "site-v40", PATH=path)
    assert upgraded.installed() == str(LIB / "releases/40") and asked.exists()


def test_a_new_releases_timer_starts_with_it_and_its_service_in_a_sandbox(upgraded):
    def add(tree: Path) -> None:
        for kind in ("timer", "service"):
            shutil.copy(
                tree / f"deploy/web/ccs-fetch.{kind}",
                tree / f"deploy/web/ccs-new.{kind}",
            )

    upgraded.publish(41, edit=add)
    SYSTEMCTL_LOG.write_text("")
    upgraded.install("web", "site-v41")
    started = [row for row in SYSTEMCTL_LOG.read_text().splitlines() if "--now" in row]
    assert any(row.startswith("enable") and "ccs-new.timer" in row for row in started)
    assert (UNITS / "ccs-new.service.d/sandbox.conf").exists()


def test_an_undo_that_stops_still_shows_its_log(upgraded):
    (LIB / "releases/2/deploy/web/tmpfiles.conf").unlink()
    upgraded.publish(18, edit=unrenderable)
    said = "The undo stopped. To end it, install site-v2 again."
    upgraded.install("web", "site-v18", refusal=said)


def publish_one_signature(machine: Machine) -> None:
    publish(machine.host, 5, machine.keys, signers=["signer-a"])


def publish_changed(machine: Machine) -> None:
    """The archive still unpacks, so only its hash shows the change."""
    with open(machine.publish(6), "ab") as tar:
        tar.write(b"\0")


def publish_release_2_as_7(machine: Machine) -> None:
    release_2, release_7 = (machine.host / f"download/site-v{n}" for n in (2, 7))
    shutil.copytree(release_2, release_7)
    (release_7 / "ccs-site-v2.tar").rename(release_7 / "ccs-site-v7.tar")


@pytest.mark.parametrize(
    "version, make, reason",
    [
        pytest.param(
            5,
            publish_one_signature,
            "needs good signatures from two release signers",
            id="one signature",
        ),
        pytest.param(
            6,
            publish_changed,
            "the archive doesn't match its hash",
            id="an archive changed after it was signed",
        ),
        pytest.param(
            7,
            publish_release_2_as_7,
            "this isn't release 7",
            id="release 2 named site-v7",
        ),
    ],
)
def test_a_release_that_does_not_verify_is_refused(upgraded, version, make, reason):
    make(upgraded)
    upgraded.install("web", f"site-v{version}", refusal=f"release: {reason}")
    assert upgraded.installed() == str(LIB / "releases/2")
    assert sorted(os.listdir(LIB / "releases")) == ["1", "2"]


def test_a_release_that_nobody_sent_is_refused(upgraded):
    missing = "No such file or directory: '"
    upgraded.install("web", "site-v9", refusal=missing)
    assert upgraded.installed() == str(LIB / "releases/2")
    assert sorted(os.listdir(LIB / "releases")) == ["1", "2"]


def test_a_rebuilt_machine_goes_back_one_release(upgraded):
    shutil.rmtree(LIB / "releases/1")
    upgraded.install("web", "site-v1", first=True)
    assert upgraded.installed() == str(LIB / "releases/1")


def test_an_older_release_is_refused(upgraded):
    shutil.rmtree(LIB / "releases/1")
    (LIB / "releases/2").rename(LIB / "releases/3")
    (LIB / "current").unlink()
    (LIB / "current").symlink_to(LIB / "releases/3")
    reason = "site-v1 is older than the installed release"
    upgraded.install("web", "site-v1", refusal=reason)
    assert upgraded.installed() == str(LIB / "releases/3")


def test_a_deleted_release_is_installed_again_and_a_killed_install_cleared(upgraded):
    (LIB / "tmp.killed").mkdir()
    shutil.rmtree(LIB / "releases/2")
    upgraded.install("web", "site-v2", first=True)
    assert os.access(LIB / "releases/2/deploy/web/publish.py", os.X_OK)
    assert not (LIB / "tmp.killed").exists()


@pytest.fixture
def certificate(upgraded) -> Path:
    return make_certificate()


def test_a_tls_key_that_others_can_read_is_refused(upgraded, certificate):
    certificate.chmod(0o644)
    reason = f"make {certificate} readable by root only"
    upgraded.install("web", "site-v2", refusal=reason)


def test_with_a_certificate_the_release_passes_nginxs_check(upgraded, certificate):
    upgraded.install("web", "site-v2")


def unloadable_nginx_site(tree: Path) -> None:
    with open(tree / "deploy/web/nginx.conf", "a") as site:
        site.write("not_a_directive;\n")


def test_a_release_whose_nginx_site_does_not_load_is_refused(upgraded, certificate):
    upgraded.publish(8, edit=unloadable_nginx_site)
    upgraded.install("web", "site-v8", refusal='unknown directive "not_a_directive"')
    assert upgraded.installed() == str(LIB / "releases/2")
    assert upgraded.served() == 2
    nginx_site = Path("/etc/nginx/sites-enabled/ccs.conf")
    assert differing({nginx_site: LIB / "releases/2/deploy/web/nginx.conf"}) == []
