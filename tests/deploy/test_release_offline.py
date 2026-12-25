"""release.py's checks that need no network: its downloads, builds and attestations."""

import multiprocessing
import runpy
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetching import git, new_repository
from harness import DEPLOY, REPO, stand_in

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


def test_a_release_signers_attestation_counts(keys, release_keyring, tmp_path):
    folder = attestation(tmp_path / "signer-a", keys, "signer-a")
    assert release_py("is_release_signer", release_keyring, folder)


def test_an_attestation_by_an_expired_signer_key_does_not_count(keys, tmp_path):
    keys.gpg(*PAST, "--quick-gen-key", "lapsed-signer", "ed25519", "sign", "1d")
    folder = attestation(tmp_path / "lapsed", keys)
    sums = folder / "SHA256SUMS"
    sign = ["--local-user", "lapsed-signer", "--detach-sign", "--armor", "-o-", sums]
    (folder / "SHA256SUMS.asc").write_bytes(keys.gpg(*PAST, *sign))
    keyring = keys.keyring(tmp_path / "keyring.gpg", "lapsed-signer")
    assert not release_py("is_release_signer", keyring, folder)


def test_an_attestation_that_adds_an_unknown_signature_does_not_count(
    keys, release_keyring, tmp_path
):
    folder = attestation(tmp_path / "mallory", keys, "signer-a", "outsider")
    assert not release_py("is_release_signer", release_keyring, folder)


def test_no_unknown_signature_rides_into_the_release_on_a_signers_one(
    keys, release_keyring, tmp_path
):
    attestations = tmp_path / "attestations"
    own = attestation(attestations / "signer-a", keys, "signer-a")
    attestation(attestations / "mallory", keys, "signer-a", "outsider")
    out = tmp_path / "out"
    out.mkdir()
    (out / "SHA256SUMS").write_bytes((own / "SHA256SUMS").read_bytes())
    build = SimpleNamespace(out=out, keyring=release_keyring)
    trusted = release_py("compare_attestations", build, attestations)
    assert trusted == (own / "SHA256SUMS.asc").read_bytes()


def test_a_pnpm_that_does_not_match_its_hash_is_refused(tmp_path, monkeypatch):
    path = stand_in(tmp_path / "bin", "curl", '#!/bin/sh\necho swapped >"$4"\n')
    monkeypatch.setenv("PATH", path)
    with pytest.raises(Exception, match="pnpm doesn't match its hash"):
        release_py("fetch_pnpm", tmp_path)


def test_only_the_fetch_is_online_and_a_forbidden_file_is_refused(
    tmp_path, monkeypatch
):
    repo, runs = tmp_path / "git", tmp_path / "runs"
    new_repository(repo)
    shutil.copy(REPO / "pnpm-lock.yaml", repo)
    git(repo, "add", "pnpm-lock.yaml")
    git(repo, "commit", "-q", "-m", "x")
    git(repo, "tag", "site-v1")
    shutil.copytree(REPO / "dist", tmp_path / "src/dist")
    (tmp_path / "src/dist/x.js").touch()
    (tmp_path / "lock").mkdir()
    path = stand_in(tmp_path / "bin", "podman", f'#!/bin/sh\necho "$*" >>{runs}\n')
    monkeypatch.setenv("PATH", path)
    (tmp_path / "tag").symlink_to(REPO)
    build = SimpleNamespace(git=repo, tag="site-v1", work=tmp_path, epoch="0")
    with pytest.raises(Exception, match="the build holds what a release may not"):
        release_py("build_site", build, "image")
    online = [r for r in runs.read_text().splitlines() if "--network=none" not in r]
    assert len(online) == 1 and " fetch --prod " in online[0]
