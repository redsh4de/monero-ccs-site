"""The documents: every path, link and alert they name."""

import re

import pytest

from harness import DEPLOY, REPO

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
    """Each script runs every file of modules.py's RUNS list, so those count too."""
    listed = re.search(r'scripts="([^"]*)"', (DEPLOY / "docs/RELEASING.md").read_text())
    modules = (DEPLOY / "modules.py").read_text()
    loaded = re.findall(r'^    "[\w.]+": "([\w/]+\.py)",$', modules, re.M)
    run = ["signer/release.py", "modules.py", *loaded]
    assert sorted(listed[1].split()) == sorted(f"deploy/{n}" for n in run)
