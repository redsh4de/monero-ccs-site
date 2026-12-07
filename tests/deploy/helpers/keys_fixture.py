"""The keys fixture, which both test suites load through pytest_plugins."""

import subprocess
from collections.abc import Iterator

import pytest

from signing import Keys


@pytest.fixture(scope="session")
def keys(tmp_path_factory) -> Iterator[Keys]:
    """Return keys made for this run, and stop their gpg-agent after it."""
    keys = Keys.create(tmp_path_factory.mktemp("gnupg"))
    yield keys
    subprocess.run(["gpgconf", "--homedir", keys.home, "--kill", "gpg-agent"])
