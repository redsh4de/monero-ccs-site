"""Shared setup for the deploy tests."""

import os
import shutil
from pathlib import Path

import pytest

from fake_server import FakeServer
from fetching import Fetcher
from signing import ADDRESS_LIST, ETC, make_etc, write_list
from web import A, WebServer


def pytest_configure(config):
    # the tests delete /etc/ccs and run the deploy scripts as root
    if os.environ.get("container") != "podman":
        pytest.exit("run them with tests/deploy/run.sh, in a container", returncode=2)


@pytest.fixture
def etc_ccs(keys) -> Path:
    """Return /etc/ccs, made afresh with the keyrings and an empty config."""
    shutil.rmtree(ETC, ignore_errors=True)
    etc = make_etc(keys)
    (etc / "config").write_text("")
    return etc


@pytest.fixture
def web(tmp_path, etc_ccs) -> WebServer:
    return WebServer(tmp_path)


@pytest.fixture
def sign_list(etc_ccs, keys):
    """Return sign(*addresses), which installs a signed list of those addresses."""

    def sign(*addresses: str) -> None:
        write_list(ADDRESS_LIST, addresses, keys)

    return sign


@pytest.fixture
def rendered(web, sign_list) -> WebServer:
    """Return a web server that has rendered release 1, listing A, once."""
    web.install(1)
    sign_list(A)
    web.push()
    web.publish()
    return web


@pytest.fixture
def server(tmp_path):
    server = FakeServer(tmp_path / "server")
    yield server
    server.stop()


@pytest.fixture(scope="module")
def host(tmp_path_factory):
    """Return a fake server that the whole test file shares."""
    server = FakeServer(tmp_path_factory.mktemp("host"))
    yield server
    server.stop()


@pytest.fixture
def fetcher(tmp_path, server) -> Fetcher:
    return Fetcher(tmp_path, server)
