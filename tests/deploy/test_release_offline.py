"""release.py's checks that need no network: its downloads, builds and attestations."""

import multiprocessing
import re
import runpy
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetching import git, new_repository
from harness import DEPLOY, REPO, run, stand_in
from signing import publish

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


def test_the_review_cuts_only_long_unchanged_runs():
    """show_diff indents each line of a hunk, so an unchanged one starts with three."""
    planted, same = b"  +" + b"b" * 400 + b"\n", b"   " + b"a" * 400 + b"\n"
    shown = release_py("cut_unchanged", planted + same)
    assert shown == planted + b"   " + b"a" * 100 + b" [cut] " + b"a" * 100 + b"\n"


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
        release_py("build_site", build)
    ran = runs.read_text().splitlines()
    online = [r for r in ran if "--network=none" not in r]
    assert len(online) == 1 and " fetch --prod " in online[0]
    mounted = re.findall(r" -v ([^:]+):", "".join(ran))
    assert {Path(folder).parent for folder in mounted} == {tmp_path}
    assert all("@sha256:" in r for r in ran)
    assert [" --ignore-scripts " in r for r in ran if " install " in r] == [True]


def test_only_the_scripts_of_the_release_before_run(keys, release_keyring, tmp_path):
    """Two signers read those, and nobody has read the tag's."""
    before, repo = tmp_path / "before", tmp_path / "repo"
    (before / "dist").mkdir(parents=True)
    new_repository(repo)
    git(repo, "tag", "site-v1")
    for folder, said in [(before, "read"), (repo, "unread")]:
        (folder / "deploy/signer").mkdir(parents=True)
        (folder / "deploy/signer/release.py").write_text(f'print("ran {said}")\n')
    publish(tmp_path / "releases", 1, keys, tree=before)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    git(repo, "tag", "site-v2")
    env = {"RELEASES": f"file://{tmp_path}/releases", "KEYRING": str(release_keyring)}
    env["ATTESTATIONS_REF"] = "refs/heads/master"
    script = DEPLOY / "signer/release.py"
    ran = run(script, "site-v2", "bob", cwd=repo, env=env).stdout
    assert "ran read\n" in ran and "ran unread\n" not in ran


def test_a_tag_is_refused_with_the_name_of_each_entry_a_review_cannot_show(tmp_path):
    repo = tmp_path / "git"
    new_repository(repo)
    (repo / "a-link").symlink_to("/etc/passwd")
    (repo / "hidden\N{ZERO WIDTH SPACE}").touch()
    (repo / ".gitattributes").touch()
    git(repo, "add", "-A")
    submodule = f"160000,{'1' * 40},a-submodule"
    git(repo, "update-index", "--add", "--cacheinfo", submodule)
    git(repo, "commit", "-q", "-m", "x")
    git(repo, "tag", "site-v1")
    build = SimpleNamespace(git=repo, tag="site-v1", work=tmp_path)
    with pytest.raises(Exception, match="more than plain files") as refused:
        release_py("take_tag", build)
    names = ["a-link", "hiddenM-bM-^@M-^K", ".gitattributes", "a-submodule"]
    assert [name for name in names if name not in str(refused.value)] == []


def test_the_first_release_is_shown_whole(tmp_path, capfd):
    names = ["pnpm-lock.yaml", "deploy/x.sh", "dist/x.html"]
    for folder in "old/files/deploy old/files/dist tag/deploy tag/dist new".split():
        (tmp_path / folder).mkdir(parents=True)
    for name in names:
        (tmp_path / "tag" / name).write_text(f"all of {name}\n")
    run("git", "init", "-q", "--bare", tmp_path / "git")
    tar = tmp_path / "ccs-site-v1.tar"
    run("tar", "-cf", tar, "-C", tmp_path / "tag", "deploy", "dist")
    build = SimpleNamespace(work=tmp_path, out=tmp_path, version=1, previous="")
    release_py("show_changes", build)
    shown = capfd.readouterr().out.splitlines()
    assert [name for name in names if f"  +all of {name}$" not in shown] == []


@pytest.mark.parametrize("answer", ["", "n", "not yet"])
def test_anything_but_a_clear_yes_signs_nothing(answer, keys, tmp_path):
    out = attestation(tmp_path / "release-site-v1", keys)
    script = f"""import runpy
from pathlib import Path
release = runpy.run_path("{DEPLOY}/signer/release.py")
build = release["Build"](1, "bob", Path("none"), Path("{tmp_path}"), "0")
release["sign_release"](build, b"")"""
    env = {"GNUPGHOME": str(keys.home)}
    command = [sys.executable, "-c", script]
    said = run(*command, input=f"{answer}\n", cwd=tmp_path, env=env).stdout
    assert said.endswith("Not signed.\n")
    assert not (out / "attestations").exists()
