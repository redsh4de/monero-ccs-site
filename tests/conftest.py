"""Shared setup: gpg keys made for this run."""

import subprocess
from collections.abc import Iterator

import pytest
from hypothesis import settings

from signing import RELEASE_SIGNERS, Keys

# the same examples every run, so a failure in CI fails the same way locally
settings.register_profile("deterministic", derandomize=True, database=None)
settings.load_profile("deterministic")


@pytest.fixture(scope="session")
def keys(tmp_path_factory) -> Iterator[Keys]:
    """Return keys made for this run, and stop their gpg-agent after it."""
    keys = Keys.create(tmp_path_factory.mktemp("gnupg"))
    yield keys
    subprocess.run(["gpgconf", "--homedir", keys.home, "--kill", "gpg-agent"])


@pytest.fixture(scope="session")
def release_keyring(keys, tmp_path_factory):
    """Return the release signers' public keys, as a server keeps them."""
    path = tmp_path_factory.mktemp("keys") / "release-signers.gpg"
    return keys.keyring(path, *RELEASE_SIGNERS)
