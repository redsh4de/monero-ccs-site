"""release.py: two identical builds, attestation, the review, and its refusals."""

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

from checks.release import unpack_release
from harness import GIT_USER, REPO, bomb, replaced, run, stand_in, tail
from signing import Keys, publish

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
OTHER_BYTES = f"{'0' * 64}  ccs-site-v2.tar\n"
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
    """Check the tag out into a new worktree in folder, as a builder does."""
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
    """Run the worktree's release.py, and answer its question."""
    script = worktree / "deploy/signer/release.py"
    options = {"cwd": worktree, "env": env, "input": f"{answer}\n", "timeout": 600}
    return run(script, *args, refusal=refusal, **options)


def build(
    repo: Path, folder: Path, tag: str, builder: str, env: dict[str, str], answer="n"
) -> Build:
    """Build the tag from a fresh worktree of site-v1, a release the builder read."""
    worktree = checkout(repo, "site-v1", folder)
    result = release(worktree, tag, builder, env=env, answer=answer)
    return Build(tag, result, worktree / f"release-{tag}")


def tree(repo: Path, root: Path) -> str:
    """Return root's files as a git tree in repo, as ATTESTATIONS_REF takes one."""
    git = {
        "GIT_DIR": str(repo / ".git"),
        "GIT_WORK_TREE": str(root),
        "GIT_INDEX_FILE": f"{root}.index",
    }
    run("git", "add", "-A", cwd=root, env=git)
    return run("git", "write-tree", env=git).stdout.strip()


def attest(root: Path, tag: str, builder: str, sums: str, keys: Keys, signer: str):
    """Write builder's attestation of sums under root, as release.py writes one."""
    folder = root / "attestations" / tag / builder
    folder.mkdir(parents=True)
    (folder / "SHA256SUMS").write_text(sums)
    keys.sign(folder / "SHA256SUMS", signer)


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
    for name in ("signer-a", "signer-b", "outsider"):
        home = tmp_path_factory.mktemp(f"gnupg-{name}")
        secret = keys.gpg("--armor", "--export-secret-keys", name).decode()
        run("gpg", "--homedir", home, "--batch", "--import", input=secret)
        homes[name] = home
    return homes


@pytest.fixture(scope="module")
def env(tmp_path_factory, repo, host, release_keyring, homes) -> dict[str, str]:
    """Return release.py's environment, with no attestations, as signer-a."""
    return {
        "RELEASES": host.url,
        "KEYRING": str(release_keyring),
        "ATTESTATIONS_REF": tree(repo, tmp_path_factory.mktemp("no-attestations")),
        "GNUPGHOME": str(homes["signer-a"]),
    }


@pytest.fixture(scope="module")
def first(tmp_path_factory, repo, env, homes) -> Build:
    """Build release 1, attested by carol, who is not a release signer."""
    carol = {**env, "GNUPGHOME": str(homes["outsider"])}
    folder = tmp_path_factory.mktemp("first")
    return build(repo, folder, "site-v1", "carol", carol, answer="y")


def test_sha256sums_is_sha256sums_own_output(first):
    checked = run("sha256sum", "--check", "SHA256SUMS", cwd=first.out).stdout
    assert checked == "ccs-site-v1.tar: OK\n"


def test_the_first_release_is_reviewed_whole_against_nothing(first):
    assert "No attestations of site-v1 to compare with." in first.result.stdout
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


def test_a_release_is_not_ready_until_two_release_signers_attest(first):
    assert "Not ready to publish" in first.said, first.said
    assert not (first.out / "SHA256SUMS.asc").exists()


def test_an_outsider_can_attest_but_does_not_count(first):
    attestation = first.out / "attestations/site-v1/carol/SHA256SUMS"
    assert attestation.read_text() == first.sums
    assert "your key isn't a current key in" in first.said, first.said


@pytest.fixture(scope="module")
def bob(tmp_path_factory, repo, env, homes, keys, first) -> Build:
    """Build release 1 again as bob, after carol and alice attested it."""
    root = tmp_path_factory.mktemp("attested-by-carol-and-alice")
    shutil.copytree(first.out / "attestations", root / "attestations")
    attest(root, "site-v1", "alice", first.sums, keys, "signer-a")
    bob = {
        **env,
        "ATTESTATIONS_REF": tree(repo, root),
        "GNUPGHOME": str(homes["signer-b"]),
    }
    folder = tmp_path_factory.mktemp("bob")
    return build(repo, folder, "site-v1", "bob", bob, answer="y")


def test_a_yes_writes_an_attestation_that_verifies(bob, release_keyring):
    folder = bob.out / "attestations/site-v1/bob"
    assert (folder / "SHA256SUMS").read_text() == bob.sums
    run(
        "gpgv",
        "--keyring",
        release_keyring,
        folder / "SHA256SUMS.asc",
        folder / "SHA256SUMS",
    )


def test_the_second_signer_sees_the_first_signers_attestation(bob):
    assert "The same bytes as alice, a release signer." in bob.said, bob.said


def test_a_builder_sees_an_outsiders_attestation_too(bob):
    assert "The same bytes as carol." in bob.said, bob.said


def test_two_release_signers_make_a_release_that_verifies(
    bob, release_keyring, tmp_path
):
    assert "Create the GitHub release site-v1" in bob.said, bob.said
    unpack_release(bob.out, release_keyring, 1, tmp_path / "files")


def test_two_builds_of_a_tag_give_the_same_sha256sums(bob, first):
    assert bob.sums == first.sums


@pytest.fixture(scope="module")
def published(tmp_path_factory, host, keys, first) -> None:
    """Publish releases 1 to 4 on the release host, each with first's files."""
    files = tmp_path_factory.mktemp("first-files")
    run("tar", "-xf", first.out / "ccs-site-v1.tar", "-C", files)
    publish(host.state, 1, keys, tree=files)
    publish(host.state, 3, keys, tree=files)
    publish(host.state, 4, keys, tree=files)
    readme = files / "deploy/README.md"
    readme.write_text(readme.read_text() + ESCAPE)
    publish(host.state, 2, keys, tree=files)


@pytest.fixture(scope="module")
def second(tmp_path_factory, repo, env, published) -> Build:
    """Build release 2, and decline to sign it."""
    return build(repo, tmp_path_factory.mktemp("second"), "site-v2", "tester", env)


def test_no_attestation_without_a_yes(second):
    assert "Not signed." in second.said, second.said
    assert not (second.out / "attestations").exists()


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
def others(tmp_path_factory, repo, env, keys, homes, second) -> Build:
    """Build release 2 after odd attestations, with a setting in each file read."""
    root = tmp_path_factory.mktemp("attested-by-eve-and-linky")
    attest(root, "site-v2", "eve", OTHER_BYTES, keys, "outsider")
    attest(root, "site-v2", "bob, a release signer", second.sums, keys, "outsider")
    linky = root / "attestations/site-v2/linky"
    linky.mkdir()
    for name in ("SHA256SUMS", "SHA256SUMS.asc"):
        (linky / name).symlink_to(homes["signer-a"] / "pubring.kbx")
    home = tmp_path_factory.mktemp("home")
    odd = {
        **env,
        "ATTESTATIONS_REF": tree(repo, root),
        "HOME": str(home),
        "GIT_EXTERNAL_DIFF": "/bin/true",
        "TAR_OPTIONS": "--exclude=*.css",
    }
    worktree = checkout(repo, "site-v1", tmp_path_factory.mktemp("others"))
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
        result = release(worktree, "site-v2", "tester", env=odd)
    finally:
        for path, text in saved.items():
            path.write_text(text) if text is not None else path.unlink()
        run("git", "-C", repo, "replace", "-d", readme.strip())
    return Build("site-v2", result, worktree / "release-site-v2")


def test_the_builders_settings_do_not_change_the_build(others, second):
    assert others.sums == second.sums


def test_an_external_diff_tool_does_not_replace_the_review(others):
    assert "(v2)" in others.review


def test_a_builder_cannot_claim_to_be_a_signer_by_name(others):
    assert "bob, a release signer" not in others.said, others.said


def test_an_outsiders_different_build_is_only_reported(others):
    reported = "eve's build differs, unsigned by a current release signer"
    assert reported in others.said, others.said
    assert others.review.startswith("Changes since site-v1:\n")


def test_an_attestation_made_of_links_is_never_read(others):
    assert "linky" not in others.said, others.said


@pytest.fixture(scope="module")
def third(tmp_path_factory, repo, env, published) -> Build:
    """Build release 3 from a tag on release 1's branch, not on release 2's."""
    return build(repo, tmp_path_factory.mktemp("third"), "site-v3", "tester", env)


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


def test_a_build_that_differs_from_a_release_signers_is_not_signed(
    tmp_path, repo, env, keys, homes, published
):
    root = tmp_path / "attested-by-mallory"
    attest(root, "site-v2", "mallory", OTHER_BYTES, keys, "signer-a")
    bob = {
        **env,
        "ATTESTATIONS_REF": tree(repo, root),
        "GNUPGHOME": str(homes["signer-b"]),
    }
    worktree = checkout(repo, "site-v2", tmp_path)
    refusal = "differs from mallory's"
    release(worktree, "site-v2", "bob", env=bob, answer="y", refusal=refusal)
    assert not (worktree / "release-site-v2/attestations").exists()


def test_a_control_byte_in_a_text_file_stops_the_build(tmp_path, repo, env):
    worktree = checkout(repo, "site-v4", tmp_path)
    refusal = "a control byte in a text file"
    release(worktree, "site-v4", "tester", env=env, answer="y", refusal=refusal)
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
    refused = release(hostile, "site-v1", "tester", env=env, refusal=refusal)
    assert "\x1b" not in refused.stderr
    assert not (hostile / "release-site-v1").exists()


def test_a_tag_of_endless_paths_stops_before_it_lists_them(tmp_path, repo, env):
    """A tree of a few objects lists 10**12 folders."""
    hostile = tmp_path / "hostile"
    run("git", "clone", "-q", "--no-hardlinks", repo, hostile)
    run("git", "-C", hostile, "checkout", "-q", "--detach", "site-v1")
    run("git", "-C", hostile, "tag", "-f", "site-v1", bomb(hostile, "site-v1"))
    refusal = "holds more than 10000 entries"
    release(hostile, "site-v1", "tester", env=env, refusal=refusal)


def test_more_attestations_than_any_release_needs_stop_it(
    tmp_path, repo, env, published
):
    root = tmp_path / "attested"
    for n in range(1001):
        (root / f"attestations/site-v2/b{n}").mkdir(parents=True)
        (root / f"attestations/site-v2/b{n}/SHA256SUMS").write_text("")
    many = {**env, "ATTESTATIONS_REF": tree(repo, root)}
    worktree = checkout(repo, "site-v1", tmp_path)
    release(worktree, "site-v2", "tester", env=many, refusal="more than 1000 entries")


def test_a_release_whose_tag_before_is_missing_stops(tmp_path, repo, env):
    """Its lockfile is what the review compares with."""
    clone = tmp_path / "clone"
    run("git", "clone", "-q", "--no-hardlinks", repo, clone)
    run("git", "-C", clone, "checkout", "-q", "--detach", "site-v2")
    run("git", "-C", clone, "tag", "-d", "site-v1")
    refusal = "there is no tag site-v1 here to compare the lockfile with"
    release(clone, "site-v2", "tester", env=env, refusal=refusal)


def test_an_output_folder_already_there_stops_it(tmp_path, repo, env):
    worktree = checkout(repo, "site-v1", tmp_path)
    (worktree / "release-site-v1").mkdir()
    release(worktree, "site-v1", "tester", env=env, refusal="already exists")


def test_a_tampered_release_before_stops_the_build(
    tmp_path, repo, env, host, server, published
):
    release_1 = server.state / "download/site-v1"
    shutil.copytree(host.state / "download/site-v1", release_1)
    with open(release_1 / "ccs-site-v1.tar", "ab") as archive:
        archive.write(b"X")
    worktree = checkout(repo, "site-v2", tmp_path)
    tampered = {**env, "RELEASES": server.url}
    refusal = "site-v1 doesn't verify"
    release(worktree, "site-v2", "tester", env=tampered, refusal=refusal)


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("v1", "tester"), id="an untagged name"),
        pytest.param(
            ("site-v1", "../x"), id="a builder name that is not a folder name"
        ),
        pytest.param(("site-v1",), id="no builder name"),
    ],
)
def test_release_py_needs_a_tag_and_a_builder_name(tmp_path, repo, env, args):
    worktree = checkout(repo, "site-v1", tmp_path)
    release(worktree, *args, env=env, refusal="usage: release.py")


def test_a_diff_that_fails_stops_the_review(tmp_path, repo, env):
    """A failed diff prints nothing, as two equal folders would."""
    worktree = checkout(repo, "site-v1", tmp_path)
    git = '#!/bin/sh\ncase "$*" in *--no-index*) kill -9 $$;; esac\nexec /usr/bin/git "$@"\n'
    broken = {**env, "PATH": stand_in(tmp_path / "bin", "git", git)}
    release(worktree, "site-v1", "tester", env=broken, refusal="git diff failed")


def test_a_tar_that_is_not_gnu_tar_stops_it(tmp_path, repo, env):
    worktree = checkout(repo, "site-v1", tmp_path)
    path = stand_in(tmp_path / "bin", "tar", '#!/bin/sh\necho "bsdtar 3.7.2"\n')
    bsd = {**env, "PATH": path}
    release(worktree, "site-v1", "tester", env=bsd, refusal="needs GNU tar")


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
    release(worktree, "site-v1", "tester", env=env, refusal=refusal)


def test_older_scripts_hand_over_to_the_release_befores(tmp_path, repo, env, published):
    worktree = checkout(repo, "site-v5", tmp_path)
    script = worktree / "deploy/signer/release.py"
    script.write_text(replaced(script.read_text(), "the packageManager", "older"))
    refusal = "the packageManager of site-v5"
    refused = release(worktree, "site-v5", "tester", env=env, refusal=refusal)
    assert "Running the scripts of site-v4." in refused.stdout
