"""The documents: every path, link and alert they name."""

import re

import pytest

from harness import DEPLOY, REPO, run
from signing import publish, write_list
from web import A, B

DOCS = [
    REPO / "README.md",
    REPO / "tests/deploy/README.md",
    *sorted(DEPLOY.rglob("*.md")),
]
IDS = [str(doc.relative_to(REPO)) for doc in DOCS]
SCRIPTS = sorted(DEPLOY.rglob("*.py"))


def anchors(text):
    """Return the section anchors a Markdown file's headings make, as GitHub does."""
    headings = re.findall(r"^#+ (.+)$", text, re.M)
    return {
        re.sub(r"[^a-z0-9 -]", "", heading.lower().replace("`", "")).replace(" ", "-")
        for heading in headings
    }


@pytest.mark.parametrize("doc", DOCS, ids=IDS)
def test_every_path_a_doc_names_exists(doc):
    named = set(
        re.findall(
            r"(?<![\w/])(?:deploy|src|tests|dev)/[A-Za-z0-9_./-]*[A-Za-z0-9_]",
            doc.read_text(),
        )
    )
    assert sorted(path for path in named if not (REPO / path).exists()) == []


@pytest.mark.parametrize("doc", DOCS, ids=IDS)
def test_every_script_and_unit_a_doc_names_exists(doc):
    """By its name alone, or with its last folders."""
    folders = ["deploy", "dev", "src", "tests"]
    paths = [f"/{p.relative_to(REPO)}" for f in folders for p in (REPO / f).rglob("*")]
    # install.py writes it
    paths.append("/ccs-undo.service")
    named = re.findall(
        r"(?<![\w./-])[\w-]+(?:/[\w-]+)*\.(?:py|sh|service|path|timer)\b",
        doc.read_text(),
    )
    named = [name.removeprefix("site-vN/") for name in named]
    lost = {name for name in named if not any(p.endswith(f"/{name}") for p in paths)}
    assert lost == set()


@pytest.mark.parametrize("doc", DOCS, ids=IDS)
def test_every_link_and_section_anchor_resolves(doc):
    text = doc.read_text()
    broken = []
    for target, anchor in re.findall(
        r"\]\(([A-Za-z0-9_./-]*\.md|)(?:#([a-z0-9-]+))?\)", text
    ):
        linked = (doc.parent / target).resolve() if target else doc
        if not linked.exists():
            broken.append(target)
        elif anchor and anchor not in anchors(linked.read_text()):
            broken.append(f"{target}#{anchor}")
    assert broken == []


def test_the_guides_checks_show_each_key_each_signer_and_a_changed_list(keys, tmp_path):
    """gpgv trusts a key that follows an armored one, which gpg must list too."""
    guide = (DEPLOY / "README.md").read_text().replace("site-vN", "site-v1")
    section = guide.split("### Check the release\n")[1].split("### Install\n")[0]
    commands = re.findall(r"^ +((?:gpgv?|sha256sum) .+)$", section, re.M)
    show_keys, check_list, check_signers, check_archive = map(str.split, commands)
    folder = publish(tmp_path, 1, keys).parent
    names = ["signer-a", "signer-b", "outsider"]
    armored = b"\n" + keys.gpg("--armor", "--export", *names[:2])
    packet = b"\xfc\xff" + len(armored).to_bytes(4) + armored
    keyring = folder / "release-signers.gpg"
    keyring.write_bytes(packet + keys.gpg("--export", *names))
    keys.keyring(folder / "address-signers.gpg", "addresser")
    listed = folder / "addresses.txt"
    write_list(listed, [A], keys)
    listed.write_text(listed.read_text().replace(A, B))
    shown = run(*show_keys, cwd=folder).stdout
    assert [name for name in names if keys.fingerprint(name) not in shown] == []
    run(*check_list, cwd=folder, refusal="BAD signature")
    signed = run(*check_signers, cwd=folder).stderr
    assert re.findall('Good signature from "(.+)"', signed) == names[:2]
    assert "ccs-site-v1.tar: OK" in run(*check_archive, cwd=folder).stdout


def test_the_docs_name_every_alert_the_scripts_raise():
    code = "\n".join(
        line
        for script in SCRIPTS
        for line in script.read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    alerts = set(re.findall(r'\b(?:check|require)\(\s*"([a-z][a-z-]+)"', code))
    assert alerts, "no alert names found in the scripts"
    docs = "\n".join(doc.read_text() for doc in DOCS)
    unnamed = [name for name in [*sorted(alerts), "page-"] if f"`{name}" not in docs]
    assert unnamed == []


def test_a_first_signer_reads_every_script_that_runs_as_them():
    """That is release.py, modules.py and each module that the two import."""
    listed = re.search(r'scripts="([^"]*)"', (DEPLOY / "docs/RELEASING.md").read_text())
    script = f"""import runpy, sys; runpy.run_path("{DEPLOY}/signer/release.py")
files = [getattr(module, "__file__", None) or "" for module in sys.modules.values()]
print(*(file for file in files if file.startswith("{DEPLOY}")))"""
    loaded = run("python3", "-I", "-c", script).stdout.split()
    ran = [f"{DEPLOY}/signer/release.py", f"{DEPLOY}/shared/modules.py", *loaded]
    assert sorted(listed[1].split()) == sorted(f[len(f"{REPO}/") :] for f in ran)
