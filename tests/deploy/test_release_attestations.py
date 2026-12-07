"""release.py's count of the attestations' signers, which needs no network."""

import multiprocessing
import runpy
from pathlib import Path
from types import SimpleNamespace

from harness import DEPLOY
from signing import RELEASE_SIGNERS

PAST = ["--faked-system-time", "20250101T000000"]


def release_py(function: str, *args):
    """Return what release.py's function returns, called in a child process.

    Loading release.py replaces the deploy's modules, so this process keeps its own.
    """
    with multiprocessing.get_context("fork").Pool(1) as pool:
        return pool.apply(call, (function, *args))


def call(function: str, *args):
    return runpy.run_path(str(DEPLOY / "signer/release.py"))[function](*args)


def attestation(folder: Path, keys, *signers: str) -> Path:
    """Write release 1's SHA256SUMS into folder, signed by each signer; return folder."""
    folder.mkdir(parents=True)
    (folder / "SHA256SUMS").write_text(f"{'0' * 64}  ccs-site-v1.tar\n")
    keys.sign(folder / "SHA256SUMS", *signers)
    return folder


def test_a_release_signers_attestation_counts(keys, tmp_path):
    folder = attestation(tmp_path / "signer-a", keys, "signer-a")
    keyring = keys.keyring(tmp_path / "keyring.gpg", *RELEASE_SIGNERS)
    assert release_py("is_release_signer", keyring, folder)


def test_an_attestation_by_an_expired_signer_key_does_not_count(keys, tmp_path):
    keys.gpg(*PAST, "--quick-gen-key", "lapsed-signer", "ed25519", "sign", "1d")
    folder = attestation(tmp_path / "lapsed", keys)
    sums = folder / "SHA256SUMS"
    sign = ["--local-user", "lapsed-signer", "--detach-sign", "--armor", "-o-", sums]
    (folder / "SHA256SUMS.asc").write_bytes(keys.gpg(*PAST, *sign))
    keyring = keys.keyring(tmp_path / "keyring.gpg", "lapsed-signer")
    assert not release_py("is_release_signer", keyring, folder)


def test_an_attestation_that_adds_an_unknown_signature_does_not_count(keys, tmp_path):
    folder = attestation(tmp_path / "mallory", keys, "signer-a", "outsider")
    keyring = keys.keyring(tmp_path / "keyring.gpg", *RELEASE_SIGNERS)
    assert not release_py("is_release_signer", keyring, folder)


def test_no_unknown_signature_rides_into_the_release_on_a_signers_one(keys, tmp_path):
    attestations = tmp_path / "attestations"
    own = attestation(attestations / "signer-a", keys, "signer-a")
    attestation(attestations / "mallory", keys, "signer-a", "outsider")
    out = tmp_path / "out"
    out.mkdir()
    (out / "SHA256SUMS").write_bytes((own / "SHA256SUMS").read_bytes())
    keyring = keys.keyring(tmp_path / "keyring.gpg", *RELEASE_SIGNERS)
    build = SimpleNamespace(out=out, keyring=keyring)
    trusted = release_py("compare_attestations", build, attestations)
    assert trusted == (own / "SHA256SUMS.asc").read_bytes()
