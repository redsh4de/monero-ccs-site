"""The checks, as the deploy scripts call them."""

import contextlib
import importlib.util
import io
import json
import os
import py_compile
import shutil
import sys
import tarfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from checks import address_list, values
from checks.build import check_build
from checks.common import Reject
from checks.lockfile import check_lockfile
from checks.release import unpack_release
from checks.site import check_site
from checks.snapshot import SNAPSHOT_FIELDS, check_snapshot, check_status
from render import runner
from shared import config, lib
from harness import DEPLOY, REPO, replaced, run
from signing import (
    CODE,
    GENERAL_FUND,
    RELEASE_SIGNERS,
    Keys,
    sign_release,
    write_list,
)
from web import B, C

COMMIT = "0" * 40
A1, A2 = B, C
UNLISTED = "8" + "E" * 94
GITLAB = "gitlab sha256=" + "b" * 64
NOW = int(time.time())
LAST = NOW - 1000
PUSHED = NOW - 10


def status(data):
    return (data if isinstance(data, str) else json.dumps(data)).encode()


@pytest.mark.parametrize("release", [1, 999_999])
def test_status_returns_the_release_and_commit(release):
    data = status({"release": release, "commit": COMMIT})
    assert check_status(data) == (release, COMMIT)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"release": True, "commit": COMMIT}, id="release true"),
        pytest.param({"release": "7", "commit": COMMIT}, id="release as a string"),
        pytest.param({"release": 0, "commit": COMMIT}, id="release 0"),
        pytest.param(
            {"release": 1_000_000, "commit": COMMIT}, id="release over 999999"
        ),
        pytest.param("[" * 100_000, id="nested past Python's recursion limit"),
        pytest.param({"release": 7, "commit": COMMIT[:39]}, id="a short commit"),
        pytest.param({"release": 7, "commit": COMMIT + "~1"}, id="more after a commit"),
        pytest.param({"release": 7}, id="a missing field"),
        pytest.param("nope", id="not JSON"),
        pytest.param([1, 2], id="a list, not an object"),
    ],
)
def test_status_refuses_a_malformed_file(data):
    with pytest.raises(Reject, match="status: "):
        check_status(status(data))


def test_snapshot_refuses_json_nested_past_pythons_recursion_limit():
    with pytest.raises(Reject, match="snapshot: "):
        check_snapshot(status("[" * 100_000))


JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(),
    lambda inner: st.lists(inner) | st.dictionaries(st.text(), inner),
)
MERGE_REQUEST = {
    "iid": 1,
    "title": "t",
    "author": "a",
    "web_url": "https://gitlab.example/mr/1",
    "created_at": "2026-01-01T00:00:00Z",
    "adds": ["p.md"],
    "upvotes": 0,
    "downvotes": 0,
}


@given(st.binary() | JSON.map(lambda value: json.dumps(value).encode()))
def test_any_status_json_is_read_or_refused_never_a_crash(data):
    for check in (check_status, check_snapshot):
        with contextlib.suppress(Reject):
            check(data)


@given(st.sampled_from(sorted(SNAPSHOT_FIELDS)), JSON)
def test_a_merge_request_with_any_field_value_is_read_or_refused_never_a_crash(
    field, value
):
    mrs = [{**MERGE_REQUEST, field: value}]
    with contextlib.suppress(Reject):
        check_snapshot(status({"merge_requests": mrs}))


def test_a_merge_request_at_every_bound_is_read():
    bounds = {"iid": 999_999_999, "upvotes": 999_999_999, "downvotes": 999_999_999}
    texts = {"title": "t" * 1_000, "author": "a" * 1_000, "adds": ["p" * 1_000]}
    mr = {**MERGE_REQUEST, **bounds, **texts, "web_url": "", "created_at": ""}
    check_snapshot(status({"merge_requests": [mr]}))


@pytest.mark.parametrize(
    "field, value, refusal",
    [
        ("iid", 0, "number"),
        ("iid", 1_000_000_000, "number"),
        ("upvotes", -1, "vote count"),
        ("downvotes", 1_000_000_000, "vote count"),
        ("adds", ["p.md", "q.md"], "files"),
        ("title", "t" * 1_001, "text field"),
        ("author", "a" * 1_001, "text field"),
        ("adds", ["p" * 1_001], "text field"),
        ("web_url", "http://gitlab.example/mr/1", "address"),
        ("created_at", "2026-01-01", "time"),
        ("x", 1, "other fields"),
    ],
)
def test_a_merge_request_field_gitlab_never_sends_is_refused(field, value, refusal):
    with pytest.raises(Reject, match=refusal):
        check_snapshot(status({"merge_requests": [{**MERGE_REQUEST, field: value}]}))


def test_a_snapshot_of_more_merge_requests_than_mrs_py_reads_is_refused():
    check_snapshot(status({"merge_requests": [MERGE_REQUEST] * 1_000}))
    with pytest.raises(Reject, match="at most 1,000 merge requests"):
        check_snapshot(status({"merge_requests": [MERGE_REQUEST] * 1_001}))


@pytest.fixture
def deploy(tmp_path) -> Path:
    """Return a copy of deploy/, for a test to plant files beside its scripts."""
    ignored = shutil.ignore_patterns("__pycache__")
    return shutil.copytree(DEPLOY, tmp_path / "deploy", ignore=ignored)


def test_a_folder_beside_a_module_never_runs(deploy, tmp_path):
    (deploy / "checks/addresses").mkdir()
    (deploy / "checks/addresses/__init__.py").write_text(
        f'open("{tmp_path}/planted", "w")\n'
    )
    result = run(deploy / "install/install.py", refusal="install.py web site-vN")
    assert not (tmp_path / "planted").exists()
    assert result.returncode == 2


def test_a_cached_pyc_never_runs(deploy, tmp_path):
    source = tmp_path / "planted.py"
    source.write_text(f'open("{tmp_path}/planted", "w")\n')
    cache = importlib.util.cache_from_source(deploy / "checks/addresses.py")
    unchecked = py_compile.PycInvalidationMode.UNCHECKED_HASH
    py_compile.compile(source, cfile=cache, invalidation_mode=unchecked)
    result = run(deploy / "install/install.py", refusal="install.py web site-vN")
    assert not (tmp_path / "planted").exists()
    assert result.returncode == 2


@pytest.fixture
def release_folder(keys, tmp_path):
    """Return make(name, signers, tar): a folder holding release 2, as published."""

    def make(
        name: str, signers: Sequence[str] = RELEASE_SIGNERS, tar: Path | None = None
    ) -> Path:
        folder = tmp_path / f"release-{name}"
        folder.mkdir()
        archive = folder / "ccs-site-v2.tar"
        if tar:
            shutil.copy(tar, archive)
        else:
            with tarfile.open(archive, "w") as release:
                for member, data in [
                    ("dist/index.html", b"<p>site</p>\n"),
                    ("deploy/render/render.py", b'print("render")\n'),
                ]:
                    info = tarfile.TarInfo(member)
                    info.size = len(data)
                    release.addfile(info, io.BytesIO(data))
        sign_release(archive, keys, signers)
        return folder

    return make


def verify(folder, keyring, dest):
    unpack_release(folder, keyring, 2, dest)


def test_a_release_unpacks(release_folder, release_keyring, tmp_path):
    dest = tmp_path / "out"
    folder = release_folder("ab")
    verify(folder, release_keyring, dest)
    assert (dest / "dist/index.html").is_file()
    assert (dest / "deploy/render/render.py").is_file()
    with open(folder / "ccs-site-v2.tar", "ab") as archive:
        archive.write(b"x")
    with pytest.raises(Reject, match="the archive doesn't match its hash"):
        verify(folder, release_keyring, tmp_path / "changed")


def test_a_keyring_path_is_read_from_the_working_folder(
    release_folder, release_keyring, tmp_path, monkeypatch
):
    folder = release_folder("ab")
    monkeypatch.chdir(release_keyring.parent)
    verify(folder, release_keyring.name, tmp_path / "out")


def test_the_same_signer_twice_counts_once(release_folder, release_keyring, tmp_path):
    folder = release_folder("aa", signers=("signer-a", "signer-a"))
    with pytest.raises(Reject, match="needs good signatures from two release signers"):
        verify(folder, release_keyring, tmp_path / "out")


def test_a_bad_signature_beside_two_good_ones_is_refused(
    keys, release_folder, release_keyring, tmp_path
):
    folder = release_folder("bad")
    other = tmp_path / "other"
    other.write_text("other\n")
    keys.sign(other, "signer-a")
    signatures = folder / "SHA256SUMS.asc"
    signatures.write_bytes(signatures.read_bytes() + Path(f"{other}.asc").read_bytes())
    with pytest.raises(Reject, match="signature is bad"):
        verify(folder, release_keyring, tmp_path / "out")


def test_unknown_signers_are_skipped(release_folder, release_keyring, tmp_path):
    folder = release_folder("abo", signers=("signer-a", "signer-b", "outsider"))
    verify(folder, release_keyring, tmp_path / "out")
    one_short = release_folder("ao", signers=("signer-a", "outsider"))
    with pytest.raises(Reject, match="needs good signatures from two release signers"):
        verify(one_short, release_keyring, tmp_path / "short")


def unsafe_tar(kind, tmp_path):
    """Return a release archive holding the site's index and one unsafe member."""
    path = tmp_path / f"{kind}.tar"
    member = tarfile.TarInfo("../x" if kind == "dotdot" else f"dist/{kind}")
    if kind == "symlink":
        member.type, member.linkname = tarfile.SYMTYPE, "/etc/passwd"
    elif kind == "device":
        member.type, member.devmajor, member.devminor = tarfile.CHRTYPE, 1, 3
    else:
        member.size = 1
    index = tarfile.TarInfo("dist/index.html")
    index.size = 12
    with tarfile.open(path, "w", format=tarfile.GNU_FORMAT) as tar:
        tar.addfile(index, io.BytesIO(b"<p>site</p>\n"))
        tar.addfile(member, io.BytesIO(b"x") if member.isfile() else None)
    return path


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param("symlink", id="a symlink"),
        pytest.param("device", id="a device"),
        pytest.param("dotdot", id="a path that climbs out with .."),
    ],
)
def test_a_release_archive_holding_an_unsafe_member_is_refused(
    kind, release_folder, release_keyring, tmp_path
):
    folder = release_folder(kind, tar=unsafe_tar(kind, tmp_path))
    with pytest.raises(Reject, match="the archive doesn't unpack"):
        verify(folder, release_keyring, tmp_path / "out")


def test_a_signed_archive_that_is_not_a_tar_is_refused(
    release_folder, release_keyring, tmp_path
):
    not_a_tar = tmp_path / "not-a.tar"
    not_a_tar.write_bytes(b"not a tar\n" * 100)
    folder = release_folder("not-a-tar", tar=not_a_tar)
    with pytest.raises(Reject, match="the archive doesn't unpack"):
        verify(folder, release_keyring, tmp_path / "out")


@pytest.mark.parametrize(
    "rewrite, refusal",
    [
        pytest.param(
            lambda sums: "sha256 " + sums[:64] + "\n",
            "isn't sha256sum's output",
            id="not sha256sum's output",
        ),
        pytest.param(
            lambda sums: sums.replace("ccs-site-v2.tar", "ccs-site-v02.tar"),
            "this isn't release 2",
            id="the archive named for release 02, not 2",
        ),
    ],
)
def test_a_malformed_sums_file_is_refused(
    rewrite, refusal, keys, release_folder, release_keyring, tmp_path
):
    folder = release_folder("sums")
    sums = folder / "SHA256SUMS"
    sums.write_text(rewrite(sums.read_text()))
    keys.sign(sums, *RELEASE_SIGNERS)
    with pytest.raises(Reject, match=refusal):
        verify(folder, release_keyring, tmp_path / "out")


@pytest.fixture(scope="session")
def tag_files(tmp_path_factory):
    """Return the tag's own files: the repository without its build."""
    tag = tmp_path_factory.mktemp("tag")
    for folder in ("src", "public"):
        shutil.copytree(REPO / folder, tag / folder)
    return tag


@pytest.fixture
def site(tmp_path):
    """Return a copy of the real build, to plant something in."""
    return shutil.copytree(REPO / "dist", tmp_path / "site")


def build(dist, tag_files):
    check_build(dist, DEPLOY, tag_files)


def plant(dist, where, text):
    """Add text to the home page's template, the first stylesheet, or a new file."""
    if where == "page":
        home = dist / "templates/home.html"
        home.write_text(replaced(home.read_text(), "</body>", f"{text}</body>"))
    elif where == "css":
        stylesheet = sorted((dist / "_astro").glob("*.css"))[0]
        stylesheet.write_text(stylesheet.read_text() + text)
    else:
        (dist / where).write_text(text)


def test_the_real_build_passes(tag_files):
    build(REPO / "dist", tag_files)


@pytest.mark.parametrize(
    "where, text",
    [
        pytest.param("_astro/x.js", "alert(1)\n", id="a script"),
        pytest.param(
            "x.svg", '<svg xmlns="x"/>\n', id="an SVG, which can carry script"
        ),
    ],
)
def test_a_build_holding_a_forbidden_file_is_refused(where, text, site, tag_files):
    plant(site, where, text)
    with pytest.raises(Reject, match="isn't a file type the site serves"):
        build(site, tag_files)


def test_a_build_holding_a_pipe_is_refused(site, tag_files):
    os.mkfifo(site / "x.html")
    with pytest.raises(Reject, match="isn't a plain file"):
        build(site, tag_files)
    (site / "x.html").unlink()
    (site / "x.html").symlink_to(REPO / "dist/404.html")
    with pytest.raises(Reject, match="x.html isn't a plain file"):
        build(site, tag_files)


def test_a_picture_that_is_not_the_tags_own_is_refused(site, tag_files):
    """A dependency could swap one for a QR code of another address."""
    with open(next(site.rglob("*.avif")), "ab") as picture:
        picture.write(b"x")
    with pytest.raises(Reject, match="isn't byte for byte a file of the tag"):
        build(site, tag_files)


def test_the_real_lockfile_passes():
    check_lockfile(REPO / "pnpm-lock.yaml")


HASH = "{integrity: sha512-" + "A" * 86 + "==}"
EVIL = "evil@https://elsewhere.example/evil.tgz"
PACKAGES = "\npackages:\n"
NOT_PNPMS = "is not one that pnpm writes for a package from the registry"


def entry(text):
    """Return the old and new text that add a package entry of these rows."""
    return PACKAGES, f"{PACKAGES}\n  x@1.0.0:\n{text}\n"


@pytest.mark.parametrize(
    "old, new",
    [
        pytest.param(
            *entry(
                f"    deprecated: 'a\n    resolution: {HASH}\n      b'\n"
                "    resolution:\n      tarball: https://elsewhere.example"
            ),
            id="a tarball beside a hash in a string",
        ),
        pytest.param(
            *entry(
                f"    resolution: {HASH}\n    engines: {{x'y: '}}\n\nimporters:\n\n"
                f"  .:\n    '}} #': {{}}\n  '{EVIL}':\n    resolution: {{}}\n\npackages:"
            ),
            id="a package in a string that a quote inside a word opens",
        ),
        pytest.param(
            *entry(
                f'    resolution: {HASH}\n    "resolutio\\u006e":\n      tarball: x'
            ),
            id="a key in an escape",
        ),
        pytest.param(
            *entry("    ? &k !!binary cmVzb2x1dGlvbg==\n    : {tarball: x}"),
            id="a tag after an anchor",
        ),
        pytest.param(
            *entry(f"    resolution: {HASH}\n    resolution:\n      tarball: x"),
            id="a field twice",
        ),
        pytest.param(
            *entry(f"    resolution: {HASH}\n    version: x/../other-1.0.0"),
            id="a version of its own",
        ),
        pytest.param(
            *entry(f"    resolution: {HASH}\n\n  x@latest:\n    resolution: {HASH}"),
            id="a name without a version",
        ),
        pytest.param(
            *entry(
                "    resolution:\n      integrity: sha512-AAAA\n"
                "      tarball: https://elsewhere.example"
            ),
            id="a tarball in block style",
        ),
        pytest.param(*entry("    resolution: {}"), id="a package without its hash"),
        pytest.param(PACKAGES, "\npackages:  # x\n", id="a section with a comment"),
        pytest.param(
            PACKAGES,
            "\nother:\n  x: y\n\npackages:\n",
            id="a section of its own",
        ),
        pytest.param(
            "\nsnapshots:\n",
            "\nsnapshots:\n\n  x@latest: {}\n",
            id="a snapshot with no version",
        ),
        pytest.param(
            "\nsnapshots:\n",
            "\nsnapshots:\n\n  x@1.0.0:\n      version: https://elsewhere.example\n",
            id="a field set deeper than a snapshot's",
        ),
        pytest.param(PACKAGES, "\n'packages':\n", id="a section in quotes"),
        pytest.param(PACKAGES, "\n? packages\n:\n", id="a section as a key"),
        pytest.param(
            "    hasBin: true\n",
            "    hasBin: true\r\n",
            id="a carriage return",
        ),
        pytest.param(
            "    packageManagerDependencies:\n",
            "    dependencies: {x: {version: link:..}}\n    packageManagerDependencies:\n",
            id="an importer in one line",
        ),
        pytest.param(
            "\nsnapshots:\n",
            "\nsnapshots:\n\n  x@1.0.0(a: {tarball: https://elsewhere.example}): {}\n",
            id="a field in a snapshot's name",
        ),
        pytest.param(
            "      pnpm:\n        specifier: 11.4.0\n        version: 11.4.0\n",
            "      pnpm:\n        specifier: 11.4.0\n"
            "        version: https://elsewhere.example/pnpm.tgz\n",
            id="an importer's tarball",
        ),
    ],
)
def test_a_lockfile_that_could_take_a_package_from_elsewhere_is_refused(
    tmp_path, old, new
):
    lockfile = tmp_path / "pnpm-lock.yaml"
    lockfile.write_text(replaced((REPO / "pnpm-lock.yaml").read_text(), old, new))
    with pytest.raises(Reject, match=NOT_PNPMS):
        check_lockfile(lockfile)


def test_a_package_with_an_apostrophe_and_bundled_packages_passes(tmp_path):
    lockfile = tmp_path / "pnpm-lock.yaml"
    old, new = entry(
        f"    resolution: {HASH}\n    deprecated: 'Broken: don''t use'\n"
        "    bundledDependencies:\n      - y"
    )
    lockfile.write_text(replaced((REPO / "pnpm-lock.yaml").read_text(), old, new))
    check_lockfile(lockfile)


def test_a_long_row_of_spaces_is_refused_at_once(tmp_path):
    lockfile = tmp_path / "pnpm-lock.yaml"
    lockfile.write_text("---\nlockfileVersion: '9.0'\n" + " " * 200_000 + "\n")
    # in a child, so a slow pattern fails in 10 s instead of hanging the suite
    script = "import sys; from checks.lockfile import check_lockfile; check_lockfile(sys.argv[1])"
    env = {"PYTHONPATH": str(DEPLOY)}
    run(sys.executable, "-c", script, lockfile, refusal=NOT_PNPMS, timeout=10, env=env)


def test_a_list_where_pnpm_writes_a_map_is_refused(tmp_path):
    lockfile = tmp_path / "pnpm-lock.yaml"
    lockfile.write_text("---\nlockfileVersion: '9.0'\npackages:\n  - x\n")
    with pytest.raises(Reject, match=NOT_PNPMS):
        check_lockfile(lockfile)


def test_a_file_with_more_than_a_plain_name_is_refused(site, tag_files):
    (site / "x\u202esj.css").write_text("")
    with pytest.raises(Reject, match="a name holds more than"):
        build(site, tag_files)


def test_a_refusal_reaches_no_terminal_as_it_is(tmp_path, capsys):
    (tmp_path / "site").mkdir()
    (tmp_path / "site/index.html").write_text('<a href="\x1b[8mx\u200b">x</a>')
    (tmp_path / "site.spans").write_text("{}")
    (tmp_path / "in").mkdir()
    for name in ["addresses", "values"]:
        (tmp_path / "in" / name).touch()
    assert not lib.accepts(check_site, tmp_path / "site", tmp_path / "in")
    said = capsys.readouterr().err
    assert "links where it may not: \\x1b[8mx\\u200b" in said and "\x1b" not in said


@pytest.mark.parametrize(
    "text",
    [
        pytest.param('<a href="https://evil.example/donate">donate</a>', id="plain"),
        pytest.param('<a href="//evil.example/">x</a>', id="protocol-relative"),
        pytest.param(
            '<a href="https:&#x2F;&#x2F;evil.example/">x</a>',
            id="behind HTML entities",
        ),
        pytest.param("http:evil.example", id="one colon"),
        pytest.param("https:////evil.example", id="more slashes"),
        pytest.param(
            '<a href="https://getmonero.org(@evil.example">x</a>', id="a user"
        ),
    ],
)
def test_a_build_linking_to_an_unlisted_host_is_refused(text, site, tag_files):
    plant(site, "page", text)
    with pytest.raises(Reject, match="evil.example, not a listed host"):
        build(site, tag_files)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("\\42", id="a backslash"),
        pytest.param("&#92;", id="a backslash as an entity"),
        pytest.param("\N{RIGHT-TO-LEFT OVERRIDE}", id="bidi"),
    ],
)
@pytest.mark.parametrize("where", ["css", "page"])
def test_a_build_holding_a_character_that_could_hide_something_is_refused(
    where, text, site, tag_files
):
    plant(site, where, f"/* {text} */")
    with pytest.raises(Reject, match="which could hide something"):
        build(site, tag_files)


def test_a_listed_host_passes_whatever_its_case_user_or_port(site, tag_files):
    plant(site, "page", '<a href="https://user@GetMonero.org:443/x">x</a>')
    build(site, tag_files)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(f"<p>{A1}</p>", id="in a page"),
        pytest.param(f"<p>{A1[:24]}</p>", id="a quarter of one"),
        pytest.param(
            "<i hidden>0</i>".join(GENERAL_FUND[i : i + 20] for i in range(0, 95, 20)),
            id="by hidden 0s",
        ),
        pytest.param(f"{A1[:30]}[##]{A1[30:]}", id="by a comment"),
        pytest.param(
            '<b title="&lt;"></b>'.join(
                GENERAL_FUND[i : i + 19] for i in range(0, 95, 19)
            ),
            id="by tags holding an encoded <",
        ),
    ],
)
def test_a_build_showing_an_address_is_refused(text, site, tag_files):
    plant(site, "page", text)
    with pytest.raises(Reject, match="holds address-like text"):
        build(site, tag_files)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param('.x::after{content:"4"}', id="a string"),
        pytest.param(".x{font-family:'4'}", id="in single quotes"),
        pytest.param(".x{color:attr(data-a)}", id="a function"),
        pytest.param(".x{mask:URL(data:image/svg+xml,%3Csvg%3E)}", id="in capitals"),
        pytest.param(".x{counter-set:list-item 4}", id="a counter"),
        pytest.param("ol{list-style:upper-alpha}", id="a list marker"),
        pytest.param(".x{mask:url(data:image/svg+xml,%3Csvg%3E)}", id="a picture"),
        pytest.param(".x{mask:url(data:image/svg+xml,%3Csvg%3E", id="a url left open"),
        pytest.param(
            '.x{mask:url(/*)}.y::after{content:"4"}/**/', id="a comment in a url"
        ),
        pytest.param("@counter-style a{}", id="a counter style"),
    ],
)
def test_a_stylesheet_that_could_show_text_is_refused(text, site, tag_files):
    plant(site, "css", text)
    with pytest.raises(Reject, match="could show text of its own"):
        build(site, tag_files)


def test_a_css_property_passes_once_the_tags_own_list_names_it(
    site, tag_files, tmp_path
):
    plant(site, "css", ".x{tab-size:4}")
    with pytest.raises(Reject, match="could show text of its own: tab-size:4"):
        build(site, tag_files)
    shutil.copytree(DEPLOY / "checks", tmp_path / "checks")
    with open(tmp_path / "checks/site-css", "a") as listed:
        listed.write("tab-size\n")
    check_build(site, tmp_path, tag_files)


def test_a_template_that_could_finish_a_character_reference_is_refused(site, tag_files):
    plant(site, "page", "&[##]#x202E;")
    with pytest.raises(Reject, match="holds an & that starts no character reference"):
        build(site, tag_files)


@pytest.fixture
def stale_keys(tmp_path):
    """Return a gpg home with a key to revoke, and one that expired in 2020."""
    stale = Keys(tmp_path / "stale")
    stale.home.mkdir(mode=0o700)
    stale.gpg("--quick-gen-key", "revoked", "ed25519", "sign", "never")
    stale.gpg(
        "--faked-system-time",
        "20200101T000000",
        "--quick-gen-key",
        "expired",
        "ed25519",
        "sign",
        "1d",
    )
    return stale


def revoke(keys, name):
    """Revoke the key with its own revocation certificate, as gpg made it."""
    certificate = keys.home / "openpgp-revocs.d" / f"{keys.fingerprint(name)}.rev"
    certificate.write_text(certificate.read_text().replace(":-----", "-----"))
    keys.gpg("--import", certificate)


def test_a_revoked_or_expired_key_does_not_count(
    keys, stale_keys, release_folder, tmp_path
):
    folder = release_folder("mixed", signers=("signer-a",))
    sums, signatures = folder / "SHA256SUMS", folder / "SHA256SUMS.asc"
    sign = ["--detach-sign", "--armor", "-o-", sums]
    signatures.write_bytes(
        signatures.read_bytes()
        + stale_keys.gpg("--local-user", "revoked", *sign)
        + stale_keys.gpg(
            "--faked-system-time", "20200101T120000", "-u", "expired", *sign
        )
    )
    revoke(stale_keys, "revoked")
    keyring = tmp_path / "mixed.gpg"
    keyring.write_bytes(
        keys.gpg("--export", "signer-a")
        + stale_keys.gpg("--export", "revoked", "expired")
    )
    with pytest.raises(Reject, match="from two release signers"):
        verify(folder, keyring, tmp_path / "out")


def test_a_list_signed_by_a_revoked_key_is_refused(keys, stale_keys, tmp_path):
    path = tmp_path / "addresses.txt"
    write_list(path, [A1], stale_keys, signer="revoked")
    revoke(stale_keys, "revoked")
    keyring = tmp_path / "address-signers.gpg"
    keyring.write_bytes(
        keys.gpg("--export", "addresser") + stale_keys.gpg("--export", "revoked")
    )
    with pytest.raises(Reject, match="signature is bad or missing"):
        address_list.check(keyring, str(path))


@pytest.fixture
def address_keyring(keys, tmp_path):
    return keys.keyring(tmp_path / "address-signers.gpg", "addresser")


def test_a_list_signed_by_the_address_signer_passes(keys, address_keyring, tmp_path):
    path = tmp_path / "addresses.txt"
    write_list(path, [A1, A2] * 500, keys)
    assert address_list.check(address_keyring, str(path)) == path.read_text()
    path.write_text(path.read_text().replace(" A", " B", 1))
    with pytest.raises(Reject, match="signature is bad or missing"):
        address_list.check(address_keyring, str(path))


FUND = f"general-fund {GENERAL_FUND} {CODE}"
NOT_SQUARE = "A" * 136  # 100 bytes, which no QR code's square of modules fills


@pytest.mark.parametrize(
    "lines, signer, refusal",
    [
        pytest.param(
            [f"{A1} {CODE}", FUND],
            "signer-a",
            "a signature is bad or missing",
            id="signed by a release signer",
        ),
        pytest.param(
            [f"{A1} {CODE}", FUND, FUND],
            "addresser",
            "address list: malformed",
            id="two general-fund lines",
        ),
        pytest.param(
            [f"{A1} {CODE}"],
            "addresser",
            "address list: malformed",
            id="no general-fund line",
        ),
        pytest.param(
            [f"{A1} {CODE}", f"not-an-address {CODE}", FUND],
            "addresser",
            "address list: malformed",
            id="a malformed address line",
        ),
        pytest.param(
            [A1, FUND],
            "addresser",
            "address list: malformed",
            id="a line without its QR code",
        ),
        pytest.param(
            [f"{A1} {NOT_SQUARE}", FUND],
            "addresser",
            "a QR code is malformed",
            id="a QR code that isn't square",
        ),
        pytest.param(
            [f"general-fund {GENERAL_FUND} {CODE}", f"{UNLISTED} {CODE}"],
            "addresser",
            "an address's checksum is wrong",
            id="a wrong checksum",
        ),
    ],
)
def test_a_malformed_or_wrongly_signed_list_is_refused(
    lines, signer, refusal, keys, address_keyring, tmp_path
):
    path = tmp_path / "addresses.txt"
    path.write_text("".join(f"{line}\n" for line in lines))
    keys.sign(path, signer)
    with pytest.raises(Reject, match=refusal):
        address_list.check(address_keyring, str(path))


@pytest.mark.parametrize(
    "name", ["none", "x" * 300 + "/list"], ids=["none", "too long"]
)
def test_no_list_is_refused_silently(tmp_path, monkeypatch, capsys, name):
    """publish.py then treats the list as empty, which closes every donation box."""
    monkeypatch.setattr(config, "ADDRESS_LIST", tmp_path / name)
    runner.verify_list(tmp_path / "verified")
    assert (tmp_path / "verified").read_text() == ""
    assert capsys.readouterr().err == ""


@pytest.fixture
def applied(tmp_path):
    """Return the values applied last: none, from 1,000 seconds ago."""
    path = tmp_path / "applied"
    path.write_text(f"updated {LAST}\n")
    return path


@pytest.fixture
def verified_list(tmp_path):
    """Return a verified list of A1 and A2, as runner.verify_list writes it."""
    path = tmp_path / "list"
    path.write_text(f"{A1} {CODE}\n{A2} {CODE}\n{FUND}\n")
    return path


def values_file(tmp_path, *lines, name="values"):
    path = tmp_path / name
    path.write_text("".join(f"{line}\n" for line in lines))
    return path


def proposal(name, address, raised="0", contributions=0):
    return f"proposal {name} raised={raised} contributions={contributions} address={address}"


def values_then_apply(path, applied, verified_list):
    checked = values.checked(path, applied, verified_list).encode()
    return values.apply_list(checked, address_list.for_proposals(verified_list))


GOOD = [
    proposal("example-funding", A1, "10", 3),
    proposal("example-no-address", "-"),
    proposal("other", A2, "0.5", 1),
    GITLAB,
    f"updated {PUSHED}",
]


def test_a_valid_values_file_passes_unchanged(applied, verified_list, tmp_path):
    """values adds the pins, and apply leaves only the proposals."""
    path = values_file(tmp_path, *GOOD)
    rows = path.read_text().splitlines(keepends=True)
    shown = [row for row in rows if row.startswith("proposal ")]
    assert values_then_apply(path, applied, verified_list) == "".join(shown)


NO_MATCH = "values: a line doesn't match"
NO_TIME = "values: the updated line is missing or in the future"
NOT_ASCII = "values: a byte isn't ASCII"


def between(separator):
    return f"{proposal('x', '-')}{separator}{proposal('y', '-')}\nupdated {PUSHED}\n"


@pytest.mark.parametrize(
    "text, reason",
    [
        pytest.param(
            f"proposal x raised=1\tcontributions=2 address={A1}\nupdated {PUSHED}\n",
            NO_MATCH,
            id="a tab in a line",
        ),
        pytest.param(
            f"{proposal('x', '-')}\nupdated {NOW + 100_000}\n",
            NO_TIME,
            id="updated more than 300 s ahead",
        ),
        pytest.param(
            f"updated {PUSHED}\n{proposal('x', '-')}\n",
            NO_TIME,
            id="no updated last line",
        ),
        pytest.param(
            f"{GITLAB}\n{GITLAB}\nupdated {PUSHED}\n", NO_MATCH, id="two gitlab lines"
        ),
        pytest.param(
            f"updated {PUSHED - 1}\nupdated {PUSHED}\n",
            NO_MATCH,
            id="two updated lines",
        ),
        pytest.param(
            f"{proposal('x', '-', '1e-05', 3)}\nupdated {PUSHED}\n",
            NO_MATCH,
            id="an exponent amount",
        ),
        pytest.param(
            f"{proposal('x', '-')} layout=cp\nupdated {PUSHED}\n",
            NO_MATCH,
            id="a stage",
        ),
        pytest.param(
            f"{proposal('x', '<script>')}\nupdated {PUSHED}\n",
            NO_MATCH,
            id="markup in a line",
        ),
        pytest.param(
            f"{proposal('x', '-')}\r\nupdated {PUSHED}\r\n",
            NO_TIME,
            id="CRLF line endings",
        ),
        pytest.param(
            "a" * 1_000_001 + f"\nupdated {PUSHED}\n",
            "values: over 1,000,000 bytes",
            id="over 1,000,000 bytes",
        ),
        pytest.param("", NO_TIME, id="an empty file"),
        pytest.param(
            f"{proposal('x', '-')}\n\nupdated {PUSHED}\n",
            NO_MATCH,
            id="an empty line in the middle",
        ),
        pytest.param(
            f"{proposal('x', '-')}\n\u00e9\nupdated {PUSHED}\n",
            NOT_ASCII,
            id="a non-ASCII byte",
        ),
        pytest.param(between("\x0b"), NO_MATCH, id="a vertical tab between lines"),
        pytest.param(between("\x0c"), NO_MATCH, id="a form feed between lines"),
        pytest.param(between("\x1c"), NO_MATCH, id="a file separator between lines"),
        pytest.param(between("\u2028"), NOT_ASCII, id="a line separator between lines"),
    ],
)
def test_values_refuses_a_malformed_file(
    text, reason, applied, verified_list, tmp_path
):
    path = tmp_path / "values"
    path.write_bytes(text.encode())
    with pytest.raises(Reject, match=reason):
        values.checked(path, applied, verified_list)


def test_updated_200_seconds_ahead_passes(applied, verified_list, tmp_path):
    path = values_file(tmp_path, proposal("x", "-"), f"updated {NOW + 200}")
    values.checked(path, applied, verified_list)


def test_no_final_newline_passes(applied, verified_list, tmp_path):
    path = tmp_path / "values"
    path.write_text(f"{proposal('x', '-')}\nupdated {PUSHED}")
    values.checked(path, applied, verified_list)


def test_not_newer_is_silent(applied, verified_list, tmp_path):
    path = values_file(tmp_path, proposal("x", "-"), f"updated {LAST}")
    with pytest.raises(Reject) as refused:
        values.checked(path, applied, verified_list)
    assert refused.value.args == (None,)


def test_a_repeated_proposal_drops_both_lines(applied, verified_list, tmp_path):
    path = values_file(
        tmp_path,
        proposal("example-funding", A1, "10", 3),
        proposal("example-funding", A1, "11", 4),
        proposal("example-no-address", "-"),
        f"updated {PUSHED}",
    )
    assert values_then_apply(path, applied, verified_list) == (
        f"{proposal('example-no-address', '-')}\n"
    )


def test_the_general_fund_is_not_a_proposal_address(applied, verified_list, tmp_path):
    path = values_file(tmp_path, proposal("x", GENERAL_FUND), f"updated {PUSHED}")
    assert values_then_apply(path, applied, verified_list) == (
        f"{proposal('x', '-')}\n"
    )


def test_without_a_list_no_address_shows(applied, tmp_path):
    path = values_file(tmp_path, proposal("x", A1), f"updated {PUSHED}")
    shown = values_then_apply(path, applied, Path("/dev/null"))
    assert shown == f"{proposal('x', '-')}\n"


def test_an_unreadable_list_fails_closed(applied, tmp_path):
    """With no list to check against, nothing is returned, so nothing applies."""
    path = values_file(tmp_path, proposal("x", A1), f"updated {PUSHED}")
    with pytest.raises(OSError, match="no-such-list"):
        values.checked(path, applied, tmp_path / "no-such-list")


def test_values_leaves_an_unlisted_address_for_apply(applied, verified_list, tmp_path):
    path = values_file(tmp_path, proposal("x", UNLISTED), f"updated {PUSHED}")
    assert values.checked(path, applied, verified_list) == path.read_text()


def test_apply_refuses_a_line_values_never_returns(verified_list):
    data = (
        f"proposal x raised=1\tcontributions=2 address={UNLISTED}\nupdated {PUSHED}\n"
    )
    with pytest.raises(Reject, match="values: a line doesn't match"):
        values.apply_list(data.encode(), address_list.for_proposals(verified_list))


def test_a_values_file_renamed_in_during_the_check_never_leaks(verified_list, tmp_path):
    """values reads the file once: what it returns is what it checked."""
    good = values_file(tmp_path, proposal("x", A1), f"updated {PUSHED}", name="good")
    evil = tmp_path / "evil"
    evil.write_text(f"proposal x raised=1\tcontributions=2 address={A1}\n")
    target, swapped = tmp_path / "values", tmp_path / "values.tmp"
    shutil.copy(good, target)
    stop = threading.Event()

    def swap():
        while not stop.is_set():
            for source in (good, evil):
                shutil.copy(source, swapped)
                os.replace(swapped, target)

    expected = good.read_text() + f"pin x {A1}\n"
    accepted = 0
    swapper = threading.Thread(target=swap)
    swapper.start()
    try:
        for _ in range(300):
            try:
                checked = values.checked(target, "/dev/null", verified_list)
            except Reject:
                continue
            accepted += 1
            assert checked == expected
    finally:
        stop.set()
        swapper.join()
    assert accepted, "values never accepted the good file, so nothing was checked"


def pinned(tmp_path, *pins):
    """Return applied values from 1,000 seconds ago, holding these pins."""
    path = tmp_path / "applied-pins"
    lines = [f"updated {LAST}", *(f"pin {pin}" for pin in pins)]
    path.write_text("".join(f"{line}\n" for line in lines))
    return path


def test_listed_addresses_shown_are_pinned_after_the_values(
    applied, verified_list, tmp_path
):
    path = values_file(tmp_path, *GOOD)
    assert values.checked(path, applied, verified_list) == (
        path.read_text() + f"pin example-funding {A1}\npin other {A2}\n"
    )


def test_kept_pins_carry_over(verified_list, tmp_path):
    path = values_file(tmp_path, proposal("example-funding", A1), f"updated {PUSHED}")
    checked = values.checked(path, pinned(tmp_path, f"other {A2}"), verified_list)
    assert f"pin other {A2}" in checked.splitlines()


@pytest.mark.parametrize(
    "lines, pins, message",
    [
        pytest.param(
            [proposal("example-no-address", A1)],
            [f"example-funding {A1}"],
            ["example-no-address shows the address of example-funding"],
            id="an address given to another proposal",
        ),
        pytest.param(
            [proposal("example-funding", A2)],
            [f"example-funding {A1}"],
            ["example-funding moves off its address"],
            id="a proposal moved to another listed address",
        ),
        pytest.param(
            [proposal("a", A1), proposal("b", A1)],
            [],
            [],
            id="two proposals with one new address",
        ),
    ],
)
def test_an_address_that_breaks_a_pin_shows_nowhere_and_is_named(
    lines, pins, message, verified_list, tmp_path
):
    path = values_file(tmp_path, *lines, f"updated {PUSHED}")
    text = values.checked(path, pinned(tmp_path, *pins), verified_list).encode()
    assert [row for row in text.decode().splitlines() if row.startswith("pin ")] == [
        f"pin {pin}" for pin in pins
    ]
    assert "address=8" not in values.apply_list(text, {A1, A2})
    assert values.moved_addresses(text) == message


def test_a_pin_whose_address_left_the_list_holds_nothing_but_stays(
    verified_list, tmp_path
):
    path = values_file(tmp_path, proposal("example-funding", A2), f"updated {PUSHED}")
    pins = pinned(tmp_path, f"example-funding {UNLISTED}")
    checked = values.checked(path, pins, verified_list).splitlines()
    assert f"pin example-funding {UNLISTED}" in checked
    assert f"pin example-funding {A2}" in checked


def test_a_proposal_pinned_to_two_listed_addresses_may_show_either(
    verified_list, tmp_path
):
    """As after a list without A1 brought A2, and a later list holds both."""
    pins = pinned(tmp_path, f"p {A1}", f"p {A2}")
    for address in (A1, A2):
        path = values_file(tmp_path, proposal("p", address), f"updated {PUSHED}")
        values.checked(path, pins, verified_list)


def test_an_unlisted_address_is_never_pinned(applied, verified_list, tmp_path):
    path = values_file(tmp_path, proposal("x", UNLISTED), f"updated {PUSHED}")
    assert "pin " not in values.checked(path, applied, verified_list)


def test_a_malformed_pin_in_the_applied_values_is_refused(verified_list, tmp_path):
    path = values_file(tmp_path, *GOOD)
    applied = pinned(tmp_path, "example-funding <b>")
    with pytest.raises(Reject, match="applied values: a pin is malformed"):
        values.checked(path, applied, verified_list)


def test_a_pin_line_in_the_push_is_refused(applied, verified_list, tmp_path):
    path = values_file(tmp_path, f"pin example-funding {A1}", f"updated {PUSHED}")
    with pytest.raises(Reject, match="values: a line doesn't match"):
        values.checked(path, applied, verified_list)


def test_a_push_its_pins_take_over_the_cap_is_refused(applied, verified_list, tmp_path):
    shown = [proposal("p", A1), f"updated {PUSHED}"]
    room = 1_000_000 - sum(len(row) + 1 for row in shown)
    filler = [proposal(f"f{i:06d}", "-") for i in range(room // 52)]
    path = values_file(tmp_path, shown[0], *filler, shown[1])
    assert path.stat().st_size <= 1_000_000
    with pytest.raises(Reject, match="values: over 1,000,000 bytes with their pins"):
        values.checked(path, applied, verified_list)


def test_a_list_row_it_doesnt_match_is_refused(applied, tmp_path):
    malformed = tmp_path / "malformed-list"
    malformed.write_text(f"{A1}\n{FUND}\n")
    path = values_file(tmp_path, *GOOD)
    with pytest.raises(Reject, match="address list: malformed"):
        values.checked(path, applied, malformed)
