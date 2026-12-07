"""Shared setup: gpg keys made for this run."""

import subprocess

import pytest
from hypothesis import settings

# the same examples every run, so a failure in CI fails the same way locally
settings.register_profile("deterministic", derandomize=True, database=None)
settings.load_profile("deterministic")


@pytest.fixture(scope="session")
def gpg(tmp_path_factory):
    """Run gpg with three new keys: the two release signers, and an outsider."""
    home = tmp_path_factory.mktemp("gnupg")

    def run(*args):
        command = ["gpg", "--homedir", home, "--batch", "--quiet"]
        command += ["--pinentry-mode", "loopback", "--passphrase", ""]
        return subprocess.run([*command, *args], check=True, capture_output=True)

    for name in ("signer-a", "signer-b", "outsider"):
        run("--quick-gen-key", name, "ed25519", "sign", "never")
    yield run
    subprocess.run(["gpgconf", "--homedir", home, "--kill", "gpg-agent"])


@pytest.fixture(scope="session")
def keyring(gpg, tmp_path_factory):
    """Return the release signers' public keys, as a server keeps them."""
    path = tmp_path_factory.mktemp("keys") / "release-signers.gpg"
    path.write_bytes(gpg("--export", "signer-a", "signer-b").stdout)
    return path
