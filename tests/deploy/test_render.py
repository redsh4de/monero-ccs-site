"""render.py and status.py, as update.py and the monitor run them."""

import html
import json
import re
import shutil
from xml.etree import ElementTree

import pytest

import lib
from guards.common import Reject
from guards.site import check_site
from guards.snapshot import check_snapshot
from harness import DEPLOY, EXAMPLE, replaced, run
from web import DIST

TEMPLATES = DIST / "templates"
RENDER = DEPLOY / "render/render.py"
STATUS = DEPLOY / "render/status.py"
# valid Monero addresses: monero-oxide's monero_base58::decode_check accepts each
ADDRESS = "4" + "1" * 88 + "2tQ6MS"
ADDRESS_ENDING_IN_H = "4" + "3" * 10 + "1" * 78 + "5z1Qmh"
ADDRESS_READ_AS_XMR_BY = "41XMRby" + "1" * 82 + "3S9Uhz"


def render(inputs, out, *cache, script=RENDER, templates=TEMPLATES, refusal=None):
    """Run render.py as lib.render does, without its copy of dist."""
    command = [*lib.RENDER_PYTHON, script, inputs, templates, out, *cache]
    return run(*command, refusal=refusal)


@pytest.fixture
def inputs(tmp_path):
    """Return a copy of the example data, for a test to edit."""
    return shutil.copytree(EXAMPLE, tmp_path / "in")


def test_a_change_to_safety_py_starts_the_body_cache_afresh(tmp_path):
    """A fix to the address rule applies to every body, not only to new ones."""
    old, new = tmp_path / "old", tmp_path / "new"
    shutil.copytree(DEPLOY / "render", old, ignore=shutil.ignore_patterns("*.pyc"))
    shutil.copytree(DEPLOY / "render", new, ignore=shutil.ignore_patterns("*.pyc"))
    safety = new / "safety.py"
    safety.write_text(replaced(safety.read_text(), "{90,}", "{8,}"))
    cache = tmp_path / "bodies"
    render(EXAMPLE, tmp_path / "with-old", cache, script=old / "render.py")
    render(EXAMPLE, tmp_path / "cached", cache, script=new / "render.py")
    render(EXAMPLE, tmp_path / "fresh", script=new / "render.py")
    run("diff", "-r", tmp_path / "cached", tmp_path / "fresh")


def test_a_body_that_fails_to_render_stops_the_render(tmp_path):
    """As a limit the child cannot set: shown as too long, it would stay cached."""
    script = shutil.copytree(
        DEPLOY / "render", tmp_path / "render", ignore=shutil.ignore_patterns("*.pyc")
    )
    bodies = script / "bodies.py"
    bodies.write_text(
        replaced(bodies.read_text(), "BODY_MEMORY = 300_000_000", "BODY_MEMORY = 2**64")
    )
    out, cache = tmp_path / "out", tmp_path / "cache"
    render(EXAMPLE, out, cache, script=script / "render.py", refusal="OverflowError")


# prints each library a body loads that the body cache's key leaves out
UNKEYED = """
import sys
sys.path.insert(0, sys.argv[1])
import bodies
loaded = {
    name.split(".")[0]
    for name, module in sys.modules.items()
    if "-packages" in str(getattr(module, "__file__", ""))
}
import render
print(*sorted(loaded - {module.__name__ for module in render.BODY_MODULES}))
"""


def test_the_body_cache_is_keyed_on_every_library_a_body_loads():
    """A patched library can change a body, so it must start the cache afresh."""
    unkeyed = run(*lib.RENDER_PYTHON, "-c", UNKEYED, DEPLOY / "render").stdout
    assert unkeyed == "\n"


KEY = """
import sys
sys.path.insert(0, sys.argv[1])
sys.version += sys.argv[2]
import render
print(render.BODY_CODE.hex())
"""


def test_the_body_cache_is_keyed_on_pythons_version():
    """Its standard library decodes a body's entities and classes its characters."""
    command = [*lib.RENDER_PYTHON, "-c", KEY, DEPLOY / "render"]
    keys = {run(*command, patch).stdout for patch in ("", " patched")}
    assert len(keys) == 2


def refused(tmp_path, planted, refusal):
    """Render with planted in place of the proposal's title, which must fail."""
    templates = shutil.copytree(TEMPLATES, tmp_path / "templates")
    page = templates / "proposal.html"
    page.write_text(replaced(page.read_text(), "[[ it.title ]]", planted))
    render(EXAMPLE, tmp_path / "out", templates=templates, refusal=refusal)


def test_a_template_cannot_reach_python_internals(tmp_path):
    refused(tmp_path, "[[ cycler.__init__.__globals__.os ]]", "unsafe")


@pytest.mark.parametrize(
    "planted, reason",
    [
        pytest.param("[[ lipsum() ]]", "uses Call", id="random text"),
        pytest.param("[[ [1, 2]|random ]]", "uses Filter", id="a random choice"),
        pytest.param('[[ "" ~ range ]]', "uses Concat", id="a place in memory"),
        pytest.param("[[ it.title.upper ]]", "prints a builtin", id="a method"),
    ],
)
def test_a_template_cannot_make_two_renders_differ(tmp_path, planted, reason):
    refused(tmp_path, planted, reason)


def test_only_a_proposals_own_text_may_link_elsewhere(inputs, tmp_path):
    """A file name may hold any character that prints, a space among them."""
    proposal = inputs / "proposals/example-funding.md"
    text = proposal.read_text() + "\n[elsewhere](https://elsewhere.example/)\n"
    proposal.unlink()
    (inputs / "proposals/ a name 1 2.md").write_text(text)
    out = tmp_path / "out"
    render(inputs, out)
    site = [out, inputs / "addresses", DEPLOY / "site-hosts"]
    check_site(*site)
    name = "proposals/ a name 1 2.html"
    end = json.loads((tmp_path / "out.spans").read_text())[name][1]
    text = (out / name).read_text()
    link = '<a href="https://elsewhere.example/">x</a>'
    (out / name).write_text(text[:end] + link + text[end:])
    refusal = "links where it may not: https://elsewhere.example/"
    with pytest.raises(Reject, match=refusal):
        check_site(*site)


def test_a_bidi_control_in_the_data_never_reaches_a_page(inputs, tmp_path):
    """check_site refuses one, so the render drops it from all it prints."""
    proposal = inputs / "proposals/example-funding.md"
    proposal.write_text(proposal.read_text() + "\nSend to: &#x202E;abc\n")
    merge_requests = json.loads((inputs / "mr/open.json").read_text())
    for merge_request in merge_requests:
        merge_request["web_url"] += "\N{RIGHT-TO-LEFT OVERRIDE}"
    (inputs / "mr/open.json").write_text(json.dumps(merge_requests))
    checked(inputs, tmp_path / "out")


def opened(inputs, title1, title2):
    """Open two merge requests by one author, a day apart."""
    merge_requests = json.loads((inputs / "mr/open.json").read_text())
    for number, title in ((901, title1), (900, title2)):
        merge_requests.append(
            {
                "iid": number,
                "title": title,
                "author": "a",
                "web_url": f"https://repo.getmonero.org/x/-/merge_requests/{number}",
                "created_at": f"2026-11-{number - 879}T10:00:00.000Z",
                "adds": [f"idea-{number}.md"],
                "upvotes": 0,
                "downvotes": 0,
            }
        )
    (inputs / "mr/open.json").write_text(json.dumps(merge_requests))


def checked(inputs, out):
    """Render as update.py does, status.json included, and check the site."""
    render(inputs, out)
    status = run(*lib.RENDER_PYTHON, STATUS, "write", inputs, "1", "0" * 40)
    (out / "status.json").write_text(status.stdout)
    check_site(out, inputs / "addresses", DEPLOY / "site-hosts")
    return out


def test_a_file_name_cannot_split_a_merged_tsv_line(inputs, tmp_path):
    """A newer merge adds a name that only splitlines() ends at the proposal's."""
    merged = inputs / "mr/merged.tsv"
    merged.write_text(merged.read_text() + "9\texample-funding.md\u2028x.md\n")
    render(inputs, tmp_path / "out")
    page = (tmp_path / "out/proposals/example-funding.html").read_text()
    assert "merge_requests/2" in page
    assert "merge_requests/9" not in page


def test_a_merged_proposal_cannot_piece_together_an_address_in_the_feed(
    inputs, tmp_path
):
    """Its amount and its author, around an &, which a reader decodes twice."""
    author = f"{'1' * 10} & {ADDRESS_READ_AS_XMR_BY[17:]}"
    proposal = inputs / "proposals/example-funding.md"
    text = re.sub(
        "(?m)^amount: .*$",
        f"amount: x{ADDRESS_READ_AS_XMR_BY[:2]}",
        proposal.read_text(),
    )
    proposal.write_text(replaced(text, "author: example", f"author: {author}"))
    checked(inputs, tmp_path / "out")


# a valid address, its every t written as &lt;, so neither side of one is a run.
# The projects JSON escapes it to &amp;lt;, which check_site decodes once to &lt;,
# whose t completes the address.
ADDRESS_AS_ENTITY = (
    "43ueUhkcCAi4rmtBLuuenfjSouoZBntz9aKFP3B7r9Xz29GR2KpLPCt85TXi6pyXaRdSiKVPe6"
    "dyLHeKfpszJiPXUG4EaWj"
).replace("t", "&lt;")


@pytest.mark.parametrize("field", ["title", "author", "date"])
def test_a_proposal_cannot_show_an_address_in_the_projects_json(
    inputs, tmp_path, field
):
    proposal = inputs / "proposals/example-funding.md"
    text = re.sub(
        f"(?m)^{field}: .*$", f"{field}: '{ADDRESS_AS_ENTITY}'", proposal.read_text()
    )
    proposal.write_text(text)
    checked(inputs, tmp_path / "out")


def test_a_proposal_named_to_end_an_address_with_its_page_is_left_out(inputs, tmp_path):
    """The h of .html ends it."""
    name = f"{ADDRESS_ENDING_IN_H[:47]}-{ADDRESS_ENDING_IN_H[47:94]}"
    shutil.copy(
        inputs / "proposals/example-funding.md", inputs / f"proposals/{name}.md"
    )
    checked(inputs, tmp_path / "out")


@pytest.mark.parametrize(
    "title, author",
    [
        pytest.param("Fund " * 2000, "example", id="past its cap"),
        pytest.param("&t Fund Fund", "*t", id="with an alias, which repeats text"),
    ],
)
def test_front_matter_that_could_print_more_than_its_cap_counts_as_none(
    inputs, tmp_path, title, author
):
    proposal = inputs / "proposals/example-funding.md"
    text = re.sub("(?m)^title: .*$", f"title: {title}", proposal.read_text())
    proposal.write_text(replaced(text, "author: example", f"author: {author}"))
    out = checked(inputs, tmp_path / "out")
    assert "Fund Fund" not in (out / "proposals/example-funding.html").read_text()


def test_a_body_that_shows_an_address_in_an_attribute_is_removed(inputs, tmp_path):
    """A code block's language becomes its class."""
    proposal = inputs / "proposals/example-funding.md"
    block = f"```{'1' * 95}\nx\n```"
    proposal.write_text(proposal.read_text() + "\n" + block + "\n")
    out = checked(inputs, tmp_path / "out")
    page = (out / "proposals/example-funding.html").read_text()
    assert "<p>[address removed]</p>" in page


def test_a_control_character_in_a_title_never_breaks_the_feed(inputs, tmp_path):
    proposal = inputs / "proposals/example-funding.md"
    title = 'title: "Fund \\v\\ud800 this"'
    text = re.sub("(?m)^title: .*$", lambda _: title, proposal.read_text())
    proposal.write_text(text)
    out = checked(inputs, tmp_path / "out")
    ElementTree.parse(out / "feed.xml")


def test_a_cached_body_renders_as_a_fresh_one(inputs, tmp_path):
    """Even one that holds a carriage return, which reading as text would change."""
    proposal = inputs / "proposals/example-funding.md"
    proposal.write_text(proposal.read_text() + "\na&#13;b\n")
    cache = tmp_path / "cache"
    for out, *used in (("fresh",), ("first", cache), ("cached", cache)):
        render(inputs, tmp_path / out, *used)
    page = "proposals/example-funding.html"
    fresh = (tmp_path / "fresh" / page).read_bytes()
    assert b"\r" in fresh and (tmp_path / "cached" / page).read_bytes() == fresh


def test_a_cache_folder_not_made_yet_is_made_with_no_proposals(inputs, tmp_path):
    shutil.rmtree(inputs / "proposals")
    (inputs / "proposals").mkdir()
    render(inputs, tmp_path / "out", tmp_path / "cache")


def test_a_proposal_whose_name_does_not_print_is_left_out(inputs, tmp_path):
    """A newline in it would split it in two in the monitor's list of pages."""
    proposals = inputs / "proposals"
    shutil.copy(proposals / "example-funding.md", proposals / "two\nlines.md")
    out = checked(inputs, tmp_path / "out")
    assert not list((out / "proposals").glob("two*"))


@pytest.mark.parametrize(
    "path, text, refusal",
    [
        pytest.param("mr/open.json", "{}", "open.json: not a list", id="an object"),
        pytest.param("mr/open.json", "[1]", "open.json: not a list", id="a number"),
        pytest.param(
            "values",
            "proposal example-funding raised=1 contributions=1\n",
            "KeyError: 'address'",
            id="a value without its address",
        ),
    ],
)
def test_a_malformed_input_stops_the_render(inputs, tmp_path, path, text, refusal):
    """Its writers write nothing else, so it is corrupt, not empty."""
    (inputs / path).write_text(text)
    render(inputs, tmp_path / "out", refusal=refusal)


@pytest.mark.parametrize(
    "adds",
    [
        pytest.param(["idea-a.md", "idea-b.md"], id="two files"),
        pytest.param(["idea-" + "0" * 1100 + ".md"], id="a name too long for a page"),
    ],
)
def test_a_merge_request_adds_a_file_only_by_one_name_a_proposal_could_have(
    inputs, tmp_path, adds
):
    """status.json holds no other, which the snapshot check could refuse."""
    opened(inputs, "One idea", "Another idea")
    merge_requests = json.loads((inputs / "mr/open.json").read_text())
    merge_requests[-2]["adds"] = adds
    (inputs / "mr/open.json").write_text(json.dumps(merge_requests))
    out = checked(inputs, tmp_path / "out")
    status = json.loads((out / "status.json").read_text())
    assert [mr["adds"] for mr in status["merge_requests"] if mr["iid"] == 901] == [[]]
    check_snapshot((out / "status.json").read_bytes())


@pytest.mark.parametrize("where", ["title", "file"])
def test_entities_in_a_merge_request_never_stop_the_update(inputs, tmp_path, where):
    """status.json holds them raw, and its values are read with entities decoded."""
    text = "&#52;" + ".".join(ADDRESS[i : i + 20] for i in range(1, 95, 20))
    opened(inputs, text if where == "title" else "One idea", "Another idea")
    if where == "file":
        merge_requests = json.loads((inputs / "mr/open.json").read_text())
        merge_requests[-2]["adds"] = [text + ".md"]
        (inputs / "mr/open.json").write_text(json.dumps(merge_requests))
    checked(inputs, tmp_path / "out")


def test_a_template_cannot_fill_the_disk(tmp_path):
    """The cap counts bytes: these pages hold fewer characters than it."""
    flood = "[% for i in range(100000) %]" + "\U0001f600" * 30 + "[% endfor %]"
    refused(tmp_path, flood, "the pages hold more than 100000000 bytes")


def test_the_feed_shows_a_proposals_text_as_text(inputs, tmp_path):
    """A feed reader shows a description as HTML."""
    proposal = inputs / "proposals/example-funding.md"
    image = 'author: <img src="https://elsewhere.example/x.png">'
    proposal.write_text(replaced(proposal.read_text(), "author: example", image))
    render(inputs, tmp_path / "out")
    feed = ElementTree.parse(tmp_path / "out/feed.xml")
    descriptions = [item.findtext("description") for item in feed.iter("item")]
    shown = html.escape(image.removeprefix("author: "))
    assert any(text.endswith(f"by {shown}") for text in descriptions)


def test_a_proposal_link_preview_gives_its_stage_and_funds(tmp_path):
    render(EXAMPLE, tmp_path)
    previews = {
        page: re.findall(
            r'<meta property="og:description" content="([^"]*)"',
            (tmp_path / f"proposals/{page}.html").read_text(),
        )
        for page in ("example-funding", "example-progress", "example-completed")
    }
    assert previews == {
        "example-funding": ["Funding required: 10 of 25 XMR raised. By example."],
        "example-progress": [
            "Work in progress: 60 XMR funded, 1 of 2 milestones done. By example."
        ],
        "example-completed": ["Completed: 9.9 XMR funded. By example."],
    }


def restore(rendered, tmp_path):
    """Return the render's input, rebuilt as the monitor does from status.json."""
    restored = tmp_path / "restored"
    (restored / "mr").mkdir(parents=True)
    run(
        *lib.RENDER_PYTHON,
        STATUS,
        "restore",
        rendered.current / "status.json",
        restored,
    )
    return restored


def test_the_merge_request_snapshot_round_trips(rendered, tmp_path):
    restored = restore(rendered, tmp_path)
    served = rendered.served("merge_requests")
    for merge_request in served:
        del merge_request["upvotes"], merge_request["downvotes"]
    expected = json.dumps(
        served, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    mrs = run(*lib.RENDER_PYTHON, STATUS, "mrs", restored)
    assert mrs.stdout.strip() == expected


def test_the_restored_input_renders_the_same_ideas_and_proposal_pages(
    rendered, tmp_path
):
    restored = restore(rendered, tmp_path)
    (restored / "proposals").symlink_to(rendered.ccs / "in/repo/proposals")
    shutil.copy(rendered.ccs / "in/repo/mr/merged.tsv", restored / "mr")
    verified = tmp_path / "addresses"
    lib.verify_list(verified)
    lib.render_values(rendered.ccs / "state/values", restored, verified)
    out = tmp_path / "out"
    lib.render(rendered.lib / "releases/1", restored, out)

    ideas = rendered.page("ideas/index.html").replace("\n", "")
    up = r"icon-thumbs-up[^<]*</span> *<span[^>]*>7</span>"
    down = r"icon-thumbs-down[^<]*</span> *<span[^>]*>1</span>"
    assert re.search(f"{up}.*{down}", ideas), "an idea's votes do not show"
    assert (out / "ideas/index.html").read_text() == rendered.page("ideas/index.html")
    run("diff", "-r", out / "proposals", rendered.current / "proposals")
