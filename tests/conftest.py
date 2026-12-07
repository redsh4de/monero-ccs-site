"""Shared setup: gpg keys made for this run."""

import pytest
from hypothesis import settings

from signing import RELEASE_SIGNERS

pytest_plugins = ["keys_fixture"]

# the same examples every run, so a failure in CI fails the same way locally
settings.register_profile("deterministic", derandomize=True, database=None)
settings.load_profile("deterministic")


@pytest.fixture(scope="session")
def keyring(keys, tmp_path_factory):
    """Return the release signers' public keys, as a server keeps them."""
    path = tmp_path_factory.mktemp("keys") / "release-signers.gpg"
    return keys.keyring(path, *RELEASE_SIGNERS)
