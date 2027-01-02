"""release.py: two identical builds, their signatures, the review, and its refusals."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from checks.common import Reject
from checks.release import unpack_release
from harness import GIT_USER, REPO, bomb, replaced, run, stand_in, tail
from signing import first_signed, publish

CAP_SYS_ADMIN = 21
CAPABILITIES = re.search(
    r"^CapEff:\s*(\w+)$", Path("/proc/self/status").read_text(), re.M
)
PRIVILEGED = bool(int(CAPABILITIES[1], 16) >> CAP_SYS_ADMIN & 1)
REASON = (
    "podman cannot run here: run the file with tests/deploy/run.sh, under rootless "
    "podman"
)
if not PRIVILEGED and os.environ.get("CI"):
    pytest.fail(REASON, pytrace=False)
pytestmark = pytest.mark.skipif(not PRIVILEGED, reason=REASON)

# an Astro hook that writes into deploy/, and prints an escape that sets the clipboard
PLANT = (
    'integrations: [mdx(), { name: "plant", hooks: { "astro:build:done": () => '
    '{ console.log("\\u001b]52;c;cGxhbnRlZA==\\u0007"); '
    'return import("node:fs").then((fs) => fs.appendFileSync("deploy/shared/gittree.py", '
    '"# PLANTED\\n")); } } }],'
)
ESCAPE = "\x1b[8mhidden\x1b[0m\n"
# a pnpm hook, which nothing may run
PNPMFILE = 'throw new Error("the tag\'s .pnpmfile.cjs ran");\n'
# a lockfile entry that no package uses, so pnpm never fetches it
PACKAGE = (
    "  planted-package@1.0.0:\n"
    f"    resolution: {{integrity: sha512-{'A' * 86}==}}\n\n"
)


@dataclass
class Build:
    """One release.py run of a tag, and the folder it writes, release-<tag>."""

    tag: str
    result: subprocess.CompletedProcess[str]
    out: Path

    @property
    def review(self) -> str:
        """Return what release.py shows in less, from "Changes since" to its question."""
        stdout = self.result.stdout
        return stdout[stdout.index("Changes since ") : stdout.rindex("Sign release-")]

    @property
    def said(self) -> str:
        """Return the end of what release.py said outside the review, on both streams."""
        before, _, after = self.result.stdout.partition(self.review)
        return f"{tail(before + after)}\n{tail(self.result.stderr)}"

    @property
    def sums(self) -> str:
        return (self.out / "SHA256SUMS").read_text()

    def members(self) -> list[tarfile.TarInfo]:
        with tarfile.open(self.out / f"ccs-{self.tag}.tar") as archive:
            return archive.getmembers()


def tag(repo: Path, name: str, edits: dict[str, Callable[[str], str]]):
    """Commit edits to site-v1's files, or new ones, and tag the commit as name."""
    run("git", "-C", repo, "checkout", "-q", "--detach", "site-v1")
    for path, edit in edits.items():
        file = repo / path
        file.write_text(edit(file.read_text() if file.exists() else ""))
    run("git", "-C", repo, "add", "-A")
    run("git", "-C", repo, "commit", "-q", "-m", name)
    run("git", "-C", repo, "tag", name)


def checkout(repo: Path, tag: str, folder: Path) -> Path:
    """Check the tag out into a new worktree in folder, as a signer does."""
    worktree = folder / tag
    run("git", "-C", repo, "worktree", "add", "-q", "--detach", worktree, tag)
    return worktree


def release(
    worktree: Path,
    *args: str,
    env: dict[str, str],
    answer: str = "n",
    refusal: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the worktree's release.py, and answer its question.

    Each tag has a release host of its own, as the host holds only what came before it.
    """
    script = worktree / "deploy/signer/release.py"
    env = {**env, "RELEASES": f"{env['RELEASES']}/{' '.join(args)}"}
    options = {"cwd": worktree, "env": env, "input": f"{answer}\n", "timeout": 600}
    return run(script, *args, refusal=refusal, **options)


def build(repo: Path, folder: Path, tag: str, env: dict[str, str], answer="n") -> Build:
    """Build the tag from a fresh worktree of site-v1, a release the signer read."""
    worktree = checkout(repo, "site-v1", folder)
    result = release(worktree, tag, env=env, answer=answer)
    return Build(tag, result, worktree / f"release-{tag}")


def digests(archive: Path, folder: str) -> dict[str, str]:
    """Return the sha256 of each file under folder in the archive, by name."""
    with tarfile.open(archive) as files:
        return {
            member.name: hashlib.sha256(files.extractfile(member).read()).hexdigest()
            for member in files.getmembers()
            if member.isfile() and member.name.startswith(folder)
        }


@pytest.fixture(scope="module")
def repo(tmp_path_factory) -> Path:
    """Return a clone of the repo, tagged with the releases the tests build."""
    repo = tmp_path_factory.mktemp("repo")
    run("git", "clone", "-q", "--no-tags", "--no-hardlinks", REPO, repo)
    run("git", "-C", repo, "config", "user.name", "tester")
    run("git", "-C", repo, "config", "user.email", "tester@example.org")
    shutil.rmtree(repo / "deploy")
    shutil.copytree(REPO / "deploy", repo / "deploy")
    # a new pin goes into release.py one release before package.json, so until then the
    # tags name the new one, without the devEngines that the lockfile pins too
    release = (repo / "deploy/signer/release.py").read_text()
    pin = "pnpm@" + re.search(r'^PNPM_VERSION = "(.+)"', release, re.M)[1]
    package = json.loads((repo / "package.json").read_text())
    if package["packageManager"] != pin:
        package["packageManager"] = pin
        del package["devEngines"]
        (repo / "package.json").write_text(json.dumps(package))
    run("git", "-C", repo, "add", "-A", "deploy", "package.json")
    run("git", "-C", repo, "commit", "-q", "--allow-empty", "-m", "deploy/ under test")
    run("git", "-C", repo, "tag", "site-v1")
    layout = "src/layouts/Layout.astro"
    css = "src/styles/global.css"
    unit = "deploy/web/ccs-publish.service"
    lock = "pnpm-lock.yaml"
    tag(
        repo,
        "site-v2",
        {
            layout: lambda text: replaced(text, "Monero CCS", "Monero CCS (v2)"),
            css: lambda text: text + ".planted {\n  color: red;\n}\n",
        },
    )
    tag(
        repo,
        "site-v3",
        {
            "astro.config.mjs": lambda text: replaced(
                text, "integrations: [mdx()],", PLANT
            ),
            unit: lambda text: replaced(
                text,
                "Type=oneshot\nUser=ccs-publish\n",
                "Type=oneshot User=ccs-publish\n",
            ),
            lock: lambda text: replaced(
                text,
                "\nignoredOptionalDependencies:",
                f"\n{PACKAGE}ignoredOptionalDependencies:",
            ),
            ".pnpmfile.cjs": lambda _: PNPMFILE,
            "deploy/README.md": lambda text: text + "++ b/new/deploy/forged.sh\n",
        },
    )
    # a carriage return, which moves a terminal back to the start of the line
    tag(repo, "site-v4", {"deploy/README.md": lambda text: text + "shown\rhidden\n"})
    tag(
        repo,
        "site-v5",
        {
            "package.json": lambda text: replaced(
                text, '"packageManager": "pnpm@', '"packageManager": "pnpm@0'
            ),
        },
    )
    return repo


@pytest.fixture(scope="module")
def homes(tmp_path_factory, keys) -> dict[str, Path]:
    """Return a gpg home for each signer, holding only that signer's secret key."""
    homes = {}
    for name in ("signer-a", "signer-b"):
        home = tmp_path_factory.mktemp(f"gnupg-{name}")
        secret = keys.gpg("--armor", "--export-secret-keys", name).decode()
        run("gpg", "--homedir", home, "--batch", "--import", input=secret)
        homes[name] = home
    return homes


@pytest.fixture(scope="module")
def env(host, release_keyring, homes) -> dict[str, str]:
    """Return release.py's environment, as signer-a."""
    return {
        "RELEASES": f"{host.url}/download",
        "KEYRING": str(release_keyring),
        "GNUPGHOME": str(homes["signer-a"]),
    }


@pytest.fixture(scope="module")
def first(tmp_path_factory, repo, env) -> Build:
    """Build and sign release 1, as its first signer."""
    return build(repo, tmp_path_factory.mktemp("first"), "site-v1", env, answer="y")


def test_sha256sums_is_sha256sums_own_output(first):
    checked = run("sha256sum", "--check", "SHA256SUMS", cwd=first.out).stdout
    assert checked == "ccs-site-v1.tar: OK\n"


def test_the_first_release_is_reviewed_whole_against_nothing(first):
    assert first.review.startswith("Changes since nothing:\n")
    assert "new/deploy/install/install.py" in first.review
    assert "+lockfileVersion: " in first.review


def test_the_archive_holds_dist_and_deploy(first):
    assert {m.name.split("/")[0] for m in first.members()} == {"dist", "deploy"}


def test_every_file_is_owned_by_root_and_dated_at_the_tags_commit(first, repo):
    commit_time = int(
        run("git", "-C", repo, "log", "-1", "--format=%ct", "site-v1").stdout
    )
    found = {(m.uid, m.gid, m.uname, m.gname, m.mtime) for m in first.members()}
    assert found == {(0, 0, "", "", commit_time)}


def test_deploy_keeps_the_tags_file_modes(first, repo):
    listed = run("git", "-C", repo, "ls-tree", "-r", "site-v1", "deploy").stdout
    modes = {"100755": 0o755, "100644": 0o644}
    expected = {}
    for line in listed.splitlines():
        details, name = line.split("\t")
        expected[name] = modes[details.split()[0]]
    found = {
        member.name: member.mode
        for member in first.members()
        if member.isfile() and member.name.startswith("deploy/")
    }
    assert found == expected


def test_one_signature_is_not_a_release(first, release_keyring, tmp_path):
    assert "Nobody has signed site-v1 before you." in first.result.stdout
    assert "Create the GitHub release site-v1" in first.said, first.said
    with pytest.raises(Reject, match="two release signers"):
        unpack_release(first.out, release_keyring, 1, tmp_path / "files")


@pytest.fixture(scope="module")
def second_signer(tmp_path_factory, repo, env, homes, host, first) -> Build:
    """Build and sign release 1 again, with the first signer's on GitHub."""
    shutil.copytree(first.out, host.state / "download/signed/site-v1/download/site-v1")
    other = {
        "RELEASES": f"{env['RELEASES']}/signed",
        "GNUPGHOME": str(homes["signer-b"]),
    }
    folder = tmp_path_factory.mktemp("second-signer")
    return build(repo, folder, "site-v1", {**env, **other}, answer="y")


def test_two_signers_make_a_release_that_verifies(
    second_signer, release_keyring, tmp_path
):
    assert "The same bytes as the first signer." in second_signer.result.stdout
    assert "Signed by two release signers." in second_signer.said, second_signer.said
    unpack_release(second_signer.out, release_keyring, 1, tmp_path / "files")


def test_two_builds_of_a_tag_give_the_same_sha256sums(second_signer, first):
    assert second_signer.sums == first.sums


@pytest.fixture(scope="module")
def published(tmp_path_factory, host, keys, first) -> None:
    """Publish the release before each of 2, 3 and 5, with first's files."""
    files = tmp_path_factory.mktemp("first-files")
    run("tar", "-xf", first.out / "ccs-site-v1.tar", "-C", files)
    publish(host.state / "download/site-v2", 1, keys, tree=files)
    publish(host.state / "download/site-v5", 4, keys, tree=files)
    readme = files / "deploy/README.md"
    readme.write_text(readme.read_text() + ESCAPE)
    publish(host.state / "download/site-v3", 2, keys, tree=files)


@pytest.fixture(scope="module")
def second(tmp_path_factory, repo, env, published) -> Build:
    """Build release 2, and decline to sign it."""
    return build(repo, tmp_path_factory.mktemp("second"), "site-v2", env)


def test_nothing_is_signed_without_a_yes(second):
    assert "Not signed." in second.said, second.said
    assert not (second.out / "SHA256SUMS.asc").exists()


def test_the_review_shows_only_what_changed_since_the_release_before(second):
    assert second.review.startswith("Changes since site-v1:\n")
    assert "new/deploy/install/install.py" not in second.review


def test_a_changed_page_shows_in_the_review(second):
    assert "(v2)" in second.review


def test_a_planted_css_rule_shows_word_by_word(second):
    assert "  +.planted{color:red}$" in second.review.splitlines()


def test_a_brace_or_semicolon_that_moved_shows(tmp_path):
    script = (REPO / "deploy/signer/release.py").read_text()
    words = re.search(r'"(--word-diff-regex=[^"]+)"', script)[1]
    old, new = tmp_path / "old.css", tmp_path / "new.css"
    old.write_text("a{b:c}d{e:f}")
    new.write_text("a{b:c;d{e:f}}")
    command = ["git", "diff", "--no-index", "--word-diff=porcelain", words, old, new]
    # git diff exits 1 when the files differ
    shown = run(*command, refusal="").stdout.splitlines()[-6:]
    assert shown == [" a{b:c", "-}", "+;", " d{e:f}", "+}", "~"]


def test_a_renamed_stylesheet_is_paired_with_the_old_one(second):
    assert re.search(r"style\.[^ ]*\.css => [^ ]*style\.", second.review)


@pytest.fixture(scope="module")
def odd_settings(tmp_path_factory, repo, env, published) -> Build:
    """Build release 2 with a setting in each file that git, tar or curl reads."""
    home = tmp_path_factory.mktemp("home")
    odd = {
        **env,
        "HOME": str(home),
        "GIT_EXTERNAL_DIFF": "/bin/true",
        "TAR_OPTIONS": "--exclude=*.css",
    }
    worktree = checkout(repo, "site-v1", tmp_path_factory.mktemp("odd"))
    crlf = "[core]\n\tautocrlf = true\n"
    settings = {
        Path("/etc/gitconfig"): crlf,
        Path("/etc/gitattributes"): "deploy/README.md export-ignore\n",
        home / ".gitconfig": crlf,
        home / ".config/git/attributes": "deploy/docs/ALERTS.md export-ignore\n",
        home / ".curlrc": "proxy = http://127.0.0.1:9\n",
        repo / ".git/config": crlf,
        repo / ".git/info/attributes": "deploy/docs/RELEASING.md export-ignore\n",
    }
    readme = run("git", "-C", repo, "rev-parse", "site-v2:deploy/README.md").stdout
    other = run("git", "-C", repo, "hash-object", "-w", "--stdin", input="swapped")
    run("git", "-C", repo, "replace", readme.strip(), other.stdout.strip())
    saved = {path: path.read_text() if path.exists() else None for path in settings}
    for path, setting in settings.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((saved[path] or "") + setting)
    try:
        result = release(worktree, "site-v2", env=odd)
    finally:
        for path, text in saved.items():
            path.write_text(text) if text is not None else path.unlink()
        run("git", "-C", repo, "replace", "-d", readme.strip())
    return Build("site-v2", result, worktree / "release-site-v2")


def test_a_signers_settings_do_not_change_the_build(odd_settings, second):
    assert odd_settings.sums == second.sums


def test_an_external_diff_tool_does_not_replace_the_review(odd_settings):
    assert "(v2)" in odd_settings.review


@pytest.fixture(scope="module")
def third(tmp_path_factory, repo, env, published) -> Build:
    """Build release 3 from a tag on release 1's branch, not on release 2's."""
    return build(repo, tmp_path_factory.mktemp("third"), "site-v3", env)


def test_a_tag_off_an_old_branch_compares_with_the_release_before_it(third):
    assert third.review.startswith("Changes since site-v2:\n")


def test_deploy_is_compared_line_by_line_so_a_joined_line_shows(third):
    assert "  +Type=oneshot User=ccs-publish$" in third.review.splitlines()


def test_no_changed_line_passes_for_the_header_of_a_file(third):
    review = third.review.splitlines()
    assert "  +++ b/new/deploy/forged.sh$" in review
    assert "+++ b/new/deploy/forged.sh$" not in review


def test_no_raw_escape_reaches_the_terminal(third):
    assert "\x1b" not in third.result.stdout + third.result.stderr
    assert "^[[8mhidden^[[0m" in third.review
    assert "^[]52;c;cGxhbnRlZA==^G" in third.result.stdout


def test_deploy_in_the_archive_is_the_tags_own_even_when_the_build_writes_to_it(
    third, repo, tmp_path
):
    tagged = tmp_path / "site-v3.tar"
    run("git", "-C", repo, "archive", "-o", tagged, "site-v3", "deploy")
    built = third.out / "ccs-site-v3.tar"
    assert digests(built, "deploy/") == digests(tagged, "deploy/")


def test_the_review_lists_a_package_the_tag_added(third):
    assert "  +  planted-package@1.0.0:$" in third.review.splitlines()


def test_a_build_that_differs_from_the_first_signers_is_not_signed(
    tmp_path, repo, env, keys, host, published
):
    before = host.state / "download/site-v2/download/site-v1"
    signed = host.state / "download/differs/site-v2/download"
    shutil.copytree(before, signed / "site-v1")
    first_signed(signed / "site-v2", keys, "signer-a", version=2)
    worktree = checkout(repo, "site-v2", tmp_path)
    other = {**env, "RELEASES": f"{env['RELEASES']}/differs"}
    refusal = "this build differs from the site-v2 on GitHub"
    release(worktree, "site-v2", env=other, answer="y", refusal=refusal)
    assert not (worktree / "release-site-v2/SHA256SUMS.asc").exists()


def test_a_control_byte_in_a_text_file_stops_the_build(tmp_path, repo, env):
    worktree = checkout(repo, "site-v4", tmp_path)
    refusal = "a control byte in a text file"
    release(worktree, "site-v4", env=env, answer="y", refusal=refusal)
    assert not (worktree / "release-site-v4").exists()


def submodule(repo: Path) -> None:
    entry = f"160000,{'1' * 40},deploy/web/zz.service"
    run("git", "-C", repo, "update-index", "--add", "--cacheinfo", entry)


def attributes(repo: Path) -> None:
    (repo / "src/.gitattributes").write_text("* export-subst\n")
    run("git", "-C", repo, "add", "src/.gitattributes")


def odd_name(repo: Path) -> None:
    (repo / "src/x\x1b[8mtxt.sj").write_text("")
    run("git", "-C", repo, "add", "src")


def tarball(repo: Path) -> None:
    """Fetch one package from another address than the registry's."""
    lock = repo / "pnpm-lock.yaml"
    text = lock.read_text()
    entry = re.search(r"\n  undici@.*\n    resolution: {integrity: [^}]*", text)
    entry = entry[0]
    lock.write_text(text.replace(entry, f"{entry}, tarball: https://elsewhere.example"))
    run("git", "-C", repo, "add", "pnpm-lock.yaml")


def copies(size: int, count: int) -> Callable[[Path], None]:
    """Return a plant that adds one blob of size bytes at count paths."""

    def plant(repo: Path) -> None:
        made = run("git", "-C", repo, "hash-object", "-w", "--stdin", input="x" * size)
        blob = made.stdout.strip()
        lines = "".join(f"100644 {blob}\tsrc/{n}\n" for n in range(count))
        run("git", "-C", repo, "update-index", "--index-info", input=lines)

    return plant


@pytest.mark.parametrize(
    "plant, refusal",
    [
        pytest.param(submodule, "more than plain files", id="submodule"),
        pytest.param(attributes, "more than plain files", id="attributes"),
        pytest.param(odd_name, "more than plain files", id="odd name"),
        pytest.param(
            copies(10**6, 101),
            "holds more than 10000 entries or 100000000 bytes",
            id="big",
        ),
        pytest.param(
            tarball,
            "is not one that pnpm writes for a package from the registry",
            id="tarball",
        ),
    ],
)
def test_a_tag_holding_what_a_release_may_not_is_refused(
    tmp_path, repo, env, plant, refusal
):
    hostile = tmp_path / "hostile"
    run("git", "clone", "-q", "--no-hardlinks", repo, hostile)
    run("git", "-C", hostile, "checkout", "-q", "--detach", "site-v1")
    plant(hostile)
    run("git", "-C", hostile, *GIT_USER, "commit", "-q", "-m", "hostile")
    run("git", "-C", hostile, "tag", "-f", "site-v1")
    refused = release(hostile, "site-v1", env=env, refusal=refusal)
    assert "\x1b" not in refused.stderr
    assert not (hostile / "release-site-v1").exists()


def test_a_tag_of_endless_paths_stops_before_it_lists_them(tmp_path, repo, env):
    """A tree of a few objects lists 10**12 folders."""
    hostile = tmp_path / "hostile"
    run("git", "clone", "-q", "--no-hardlinks", repo, hostile)
    run("git", "-C", hostile, "checkout", "-q", "--detach", "site-v1")
    run("git", "-C", hostile, "tag", "-f", "site-v1", bomb(hostile, "site-v1"))
    refusal = "holds more than 10000 entries"
    release(hostile, "site-v1", env=env, refusal=refusal)


def test_a_release_whose_tag_before_is_missing_stops(tmp_path, repo, env):
    """Its lockfile is what the review compares with."""
    clone = tmp_path / "clone"
    run("git", "clone", "-q", "--no-hardlinks", repo, clone)
    run("git", "-C", clone, "checkout", "-q", "--detach", "site-v2")
    run("git", "-C", clone, "tag", "-d", "site-v1")
    refusal = "there is no tag site-v1 here to compare the lockfile with"
    release(clone, "site-v2", env=env, refusal=refusal)


def test_an_output_folder_already_there_stops_it(tmp_path, repo, env):
    worktree = checkout(repo, "site-v1", tmp_path)
    (worktree / "release-site-v1").mkdir()
    release(worktree, "site-v1", env=env, refusal="already exists")


def test_a_tampered_release_before_stops_the_build(
    tmp_path, repo, env, host, server, published
):
    release_1 = server.state / "download/site-v2/download/site-v1"
    shutil.copytree(host.state / "download/site-v2/download/site-v1", release_1)
    with open(release_1 / "ccs-site-v1.tar", "ab") as archive:
        archive.write(b"X")
    worktree = checkout(repo, "site-v2", tmp_path)
    tampered = {**env, "RELEASES": f"{server.url}/download"}
    refusal = "site-v1 doesn't verify"
    release(worktree, "site-v2", env=tampered, refusal=refusal)


@pytest.mark.parametrize("args", [(), ("v1",), ("site-v1", "bob")])
def test_release_py_takes_a_tag_and_nothing_else(tmp_path, repo, env, args):
    worktree = checkout(repo, "site-v1", tmp_path)
    release(worktree, *args, env=env, refusal="usage: release.py site-vN")


def test_a_diff_that_fails_stops_the_review(tmp_path, repo, env):
    """A failed diff prints nothing, as two equal folders would."""
    worktree = checkout(repo, "site-v1", tmp_path)
    git = '#!/bin/sh\ncase "$*" in *--no-index*) kill -9 $$;; esac\nexec /usr/bin/git "$@"\n'
    broken = {**env, "PATH": stand_in(tmp_path / "bin", "git", git)}
    release(worktree, "site-v1", env=broken, refusal="git diff failed")


def test_a_tar_that_is_not_gnu_tar_stops_it(tmp_path, repo, env):
    worktree = checkout(repo, "site-v1", tmp_path)
    path = stand_in(tmp_path / "bin", "tar", '#!/bin/sh\necho "bsdtar 3.7.2"\n')
    bsd = {**env, "PATH": path}
    release(worktree, "site-v1", env=bsd, refusal="needs GNU tar")


@pytest.mark.parametrize(
    "name",
    [pytest.param("shared/gittree.py", id="changed"), pytest.param("x", id="added")],
)
def test_release_1_runs_only_from_a_checkout_of_its_tag(tmp_path, repo, env, name):
    """Nothing has signed its scripts, so only the ones the signer read may run."""
    worktree = checkout(repo, "site-v1", tmp_path)
    with open(worktree / "deploy" / name, "a") as script:
        script.write("# changed\n")
    refusal = "run release 1 from a checkout of site-v1 itself"
    release(worktree, "site-v1", env=env, refusal=refusal)


def test_older_scripts_hand_over_to_the_release_befores(tmp_path, repo, env, published):
    worktree = checkout(repo, "site-v5", tmp_path)
    script = worktree / "deploy/signer/release.py"
    script.write_text(replaced(script.read_text(), "the packageManager", "older"))
    refusal = "the packageManager of site-v5"
    refused = release(worktree, "site-v5", env=env, refusal=refusal)
    assert "Running the scripts of site-v4." in refused.stdout
