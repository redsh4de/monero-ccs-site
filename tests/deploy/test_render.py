"""render.py, as publish.py and the monitor run it."""

import html
import json
import re
import shutil
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

import pytest

from checks.common import Reject
from checks.site import check_site
from checks.snapshot import check_snapshot
from render import runner
from harness import DEPLOY, EXAMPLE, REPO, replaced, run
from render.inputs import read_merge_requests
from shared import lib
from web import DIST, A

TEMPLATES = DIST / "templates"
RENDER = DEPLOY / "render/render.py"
# valid Monero addresses: monero-oxide's monero_base58::decode_check accepts each
ADDRESS = "4" + "1" * 88 + "2tQ6MS"
ADDRESS_ENDING_IN_H = "4" + "3" * 10 + "1" * 78 + "5z1Qmh"
ADDRESS_READ_AS_XMR_BY = "41XMRby" + "1" * 82 + "3S9Uhz"


def render(inputs, out, script=RENDER, templates=TEMPLATES, refusal=None):
    """Run render.py as runner.py does, without its limits and its copy of dist."""
    done = run(script, inputs, templates, out, refusal=refusal)
    Path(f"{out}.spans").write_text(done.stdout)


def rules(selector):
    """Return each rule that the built stylesheet has for a selector, in order."""
    css = next(DIST.glob("_astro/*.css")).read_text()
    scope = r"(?:\[data-astro-cid-\w+\])?"
    rule = rf"(?<=[}}{{]){re.escape(selector)}{scope}\{{([^}}]*)\}}"
    return re.findall(rule, css)


@pytest.fixture
def inputs(tmp_path):
    """Return a copy of the example data, for a test to edit."""
    return shutil.copytree(EXAMPLE, tmp_path / "in")


def test_a_body_that_fails_to_render_stops_the_render(tmp_path):
    """A limit the child cannot set must not show every body as too long."""
    deploy = shutil.copytree(DEPLOY, tmp_path / "deploy")
    bodies = deploy / "render/bodies.py"
    bodies.write_text(
        replaced(bodies.read_text(), "BODY_MEMORY = 300_000_000", "BODY_MEMORY = 2**64")
    )
    script = deploy / "render/render.py"
    render(EXAMPLE, tmp_path / "out", script=script, refusal="OverflowError")


def with_a_flaw(tmp_path, planted):
    """Return a release whose render runs planted once it wrote its pages."""
    release = tmp_path / "release"
    shutil.copytree(DIST, release / "dist")
    shutil.copytree(DEPLOY, release / "deploy")
    script = release / "deploy/render/render.py"
    last = "    print(json.dumps(spans))\n"
    script.write_text(replaced(script.read_text(), last, f"{last}    {planted}\n"))
    return release


@pytest.mark.parametrize(
    "planted, refusal",
    [
        pytest.param("open('/etc/passwd')", "Permission denied", id="reads"),
        pytest.param(
            "open(f'/proc/{__import__(\"os\").getppid()}/environ')",
            "Permission denied",
            id="reads another process",
        ),
        pytest.param("open(in_dir / 'values', 'a')", "Permission denied", id="writes"),
        pytest.param(
            "(out / 'a.html').symlink_to('/etc/passwd')",
            "Permission denied",
            id="links",
        ),
        pytest.param("write(out / 'a.js', '')", "which is no page", id="adds a script"),
        pytest.param(
            "write(out / '404.html', '')", "File exists", id="replaces a file"
        ),
        pytest.param(
            "write(out / '404.html/a.html', '')",
            "which is no page",
            id="puts a folder over a file",
        ),
    ],
)
def test_a_flaw_in_the_render_reaches_nothing_but_its_pages(
    inputs, tmp_path, capfd, planted, refusal
):
    release = with_a_flaw(tmp_path, planted)
    with pytest.raises(lib.FAILED) as stop:
        runner.render(release, inputs, tmp_path / "out")
    assert refusal in f"{capfd.readouterr().err}{stop.value}"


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
    check_site(out, inputs)
    name = "proposals/ a name 1 2.html"
    end = json.loads((tmp_path / "out.spans").read_text())[name][1]
    text = (out / name).read_text()
    link = '<a href="https://elsewhere.example/">x</a>'
    (out / name).write_text(text[:end] + link + text[end:])
    refusal = "links where it may not: https://elsewhere.example/"
    with pytest.raises(Reject, match=refusal):
        check_site(out, inputs)


def test_a_bidi_control_in_the_data_never_reaches_a_page(inputs, tmp_path):
    """check_site refuses one, so the render drops it from all it prints."""
    proposal = inputs / "proposals/example-funding.md"
    text = replaced(proposal.read_text(), "title: Example", "title: E&rlm;")
    proposal.write_text(text + "\nSend to: &#x202E;abc\n")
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


def test_a_merged_proposal_is_no_idea(inputs, tmp_path):
    path = inputs / "mr/open.json"
    path.write_text(replaced(path.read_text(), "example-idea.md", "example-funding.md"))
    page = (checked(inputs, tmp_path / "out") / "ideas/index.html").read_text()
    assert "Example idea" not in page


def words(text):
    """Return what a reader sees of some HTML, its spaces folded."""
    return " ".join(html.unescape(re.sub("<[^>]*>", " ", text)).split())


def cards(out, page):
    return re.findall("<article.*?</article>", (out / page).read_text(), re.S)


ALICE = """---
layout: {layout}
title: {name}
author: {name}
date: October 10, 2026
amount: 25
milestones:
  - name: Design
    funds: 40% (10 XMR)
    done: 2 November 2026
    status: finished
  - name: Code
    funds: 60% (15 XMR)
    done:
    status: unfinished
payouts:
  - date: 5 November 2026
    amount: 10
  - date:
    amount: 15
---

## What

A wallet for everyone.
"""


@pytest.mark.parametrize(
    "layout, name, stage, lists",
    [
        ("fr", "0xfffc", "Funding Required", ["funding-required"]),
        ("wip", "Bob & Napoly", "Work in Progress", ["work-in-progress"]),
        ("cp", "<b>B</b> *and* [C](https://a.b)", "Completed", ["completed-proposals"]),
        ("", "alice", "Home", []),
    ],
    ids=["funding required", "in progress", "completed", "in no list"],
)
def test_a_proposal_shows_what_its_file_says(
    inputs, tmp_path, layout, name, stage, lists
):
    """On its page, and on a card in the list of its layout only."""
    text = ALICE.format(layout=layout, name=name)
    (inputs / "proposals/alice-wallet.md").write_text(text)
    out = checked(inputs, tmp_path / "out")
    page = words((out / "proposals/alice-wallet.html").read_text())
    for part in [
        f" {stage} {name} {name} October 10, 2026 ",
        " What A wallet for everyone. ",
        " Design Finished Amount: 40% (10 XMR) Completion date: 2 November 2026"
        " Code Unfinished To be paid: 60% (15 XMR) Payouts ",
        " 5 November 2026 Funds awarded: 10 No date given Amount: 15 ",
    ]:
        assert part in page
    shown = [
        (where, words(card).startswith(f"{name} {name} October 10, 2026 25 XMR"))
        for where in ["funding-required", "work-in-progress", "completed-proposals"]
        for card in cards(out, f"{where}/index.html")
        if 'href="/proposals/alice-wallet.html"' in card
    ]
    assert shown == [(where, True) for where in lists]


def change_idea(inputs, *changes):
    """Open the example idea once with each of these changes, and nothing else."""
    path = inputs / "mr/open.json"
    *_, idea = json.loads(path.read_text())
    path.write_text(json.dumps([{**idea, **change} for change in changes]))


@pytest.mark.parametrize(
    "title, shown",
    [
        *(
            pytest.param(text, text, id=text.split(" ")[0])
            for text in [
                "Alice builds a wallet",
                "Wallet <script>alert(1)</script>",
                '<a href="https://evil.example">Wallet</a>',
                "[Wallet](https://evil.example) & *more*",
                "Code &lt;b&gt; & &#0;",
            ]
        ),
        pytest.param(f"To {ADDRESS}", "[address removed]", id="an address"),
        pytest.param(
            " ".join(re.findall(".{1,4}", ADDRESS)), "[address removed]", id="in groups"
        ),
        pytest.param(
            f"{ADDRESS[:47]}\N{ZERO WIDTH SPACE}{ADDRESS[47:]}",
            "[address removed]",
            id="split by a zero-width space",
        ),
        pytest.param(
            f"{ADDRESS[:47]}&#{ord(ADDRESS[47])};{ADDRESS[48:]}",
            "[address removed]",
            id="partly in HTML codes",
        ),
        pytest.param(
            "\N{RIGHT-TO-LEFT OVERRIDE}Wallet", "Wallet", id="an invisible mark"
        ),
    ],
)
def test_an_idea_shows_its_title_author_and_day_and_links_to_gitlab_only(
    inputs, tmp_path, title, shown
):
    change_idea(inputs, {"title": title})
    out = checked(inputs, tmp_path / "out")
    [card] = cards(out, "ideas/index.html")
    assert words(card) == f"{shown} example October 20, 2026 7 1"
    merge_request = "monero-project/ccs-proposals/-/merge_requests/1"
    links = re.findall('(?:href|src)="([^"]*)"', card)
    assert links == [f"https://repo.getmonero.org/{merge_request}"]
    assert not (out / "proposals/example-idea.html").exists()


def test_an_idea_at_another_host_has_no_link(inputs, tmp_path):
    change_idea(inputs, {"web_url": "https://evil.example/701"})
    [card] = cards(checked(inputs, tmp_path / "out"), "ideas/index.html")
    assert "Example idea" in card and "href=" not in card


def test_every_open_idea_shows(inputs, tmp_path):
    change_idea(inputs, *({"adds": [f"{n}.md"]} for n in range(150)))
    assert len(cards(checked(inputs, tmp_path / "out"), "ideas/index.html")) == 150


def test_a_heading_takes_no_place_of_the_donation_card(inputs, tmp_path):
    """The button opens the first element of the page with the id it names."""
    proposal = inputs / "proposals/example-funding.md"
    proposal.write_text(proposal.read_text() + "\n## Summary\n")
    out = checked(inputs, tmp_path / "out")
    page = (out / "proposals/example-funding.html").read_text()
    opens = re.search('popovertarget="([^"]*)"[^>]*>Contribute<', page)[1]
    card = re.search(rf'<(\w+) id="{opens}".*?</\1>', page, re.S)[0]
    assert 'href="monero:' in card


def test_the_home_page_asks_no_money_for_a_funded_proposal(tmp_path):
    render(EXAMPLE, tmp_path / "out")
    page = (tmp_path / "out/index.html").read_text()
    assert "Example funding" in page and "Example fully funded" not in page


def test_two_ideas_in_files_of_the_same_name_both_show(inputs, tmp_path):
    opened(inputs, "First idea", "Second idea")
    merge_requests = inputs / "mr/open.json"
    merge_requests.write_text(
        replaced(merge_requests.read_text(), "idea-901", "idea-900")
    )
    page = (checked(inputs, tmp_path / "out") / "ideas/index.html").read_text()
    assert "First idea" in page and "Second idea" in page


def checked(inputs, out):
    """Render as publish.py does, status.json included, and check the site."""
    render(inputs, out)
    status = {"merge_requests": read_merge_requests(inputs / "mr")}
    (out / "status.json").write_text(json.dumps(status))
    check_site(out, inputs)
    return out


def test_a_file_name_cannot_split_a_merged_tsv_line(inputs, tmp_path):
    """A newer merge adds a name that only splitlines() ends at the proposal's."""
    merged = inputs / "mr/merged.tsv"
    merged.write_text(merged.read_text() + "9\t\texample-funding.md\u2028x.md\n")
    render(inputs, tmp_path / "out")
    page = (tmp_path / "out/proposals/example-funding.html").read_text()
    assert "merge_requests/2" in page
    assert "merge_requests/9" not in page


def test_an_old_link_to_a_renamed_proposal_leads_to_it(inputs, tmp_path):
    out = checked(inputs, tmp_path / "out")
    page = (out / "proposals/example-first-name.html").read_text()
    assert '<a href="/proposals/example-funding.html">Example funding' in page


def test_a_new_proposal_takes_a_name_that_another_one_had(inputs, tmp_path):
    proposals = inputs / "proposals"
    shutil.copy(proposals / "example-funded.md", proposals / "example-first-name.md")
    out = checked(inputs, tmp_path / "out")
    page = (out / "proposals/example-first-name.html").read_text()
    assert "This proposal has moved" not in page


def test_a_file_once_named_only_md_leaves_no_page(inputs, tmp_path):
    merged = inputs / "mr/merged.tsv"
    text = replaced(merged.read_text(), "example-first-name.md", ".md")
    merged.write_text(text)
    out = tmp_path / "out"
    runner.render(REPO, inputs, out)
    assert not (out / "proposals/.html").exists()


def test_a_file_name_whose_escapes_complete_an_address_stops_no_update(
    inputs, tmp_path
):
    """The accent becomes %C3%A9 in a link, and C3A9 is what the address lacks."""
    proposals = inputs / "proposals"
    name = f"82TFauPiYEj1\N{LATIN SMALL LETTER E WITH ACUTE}{'1' * 73}6r34ou.md"
    shutil.copy(proposals / "example-funded.md", proposals / name)
    checked(inputs, tmp_path / "out")


def test_the_feed_dates_a_proposal_by_its_merge(inputs, tmp_path):
    merged = inputs / "mr/merged.tsv"
    merged.write_text(replaced(merged.read_text(), "2026-10-10", "2026-11-20"))
    render(inputs, tmp_path / "out")
    assert "<pubDate>Fri, 20 Nov 2026" in (tmp_path / "out/feed.xml").read_text()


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
    block = f"```{'K' * 95}\nx\n```"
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


def test_a_link_or_a_name_that_does_not_print_is_left_out(inputs, tmp_path):
    """A newline would split a name in two in the monitor's list of pages."""
    proposals = inputs / "proposals"
    shutil.copy(proposals / "example-funding.md", proposals / "two\nlines.md")
    (proposals / "linked.md").symlink_to("/etc/passwd")
    (proposals / "notes.txt").write_text("x")
    (proposals / "drafts").mkdir()
    (proposals / "drafts/bob.md").write_text("x")
    out = checked(inputs, tmp_path / "out")
    assert not list((out / "proposals").glob("two*"))
    assert not list((out / "proposals").rglob("notes*"))
    assert not list((out / "proposals").rglob("bob*"))
    assert not (out / "proposals/linked.html").exists()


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
        pytest.param(["4" * 1_000_000 + ".md"], id="a name that is slow to redact"),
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
def test_entities_in_a_merge_request_never_stop_the_site(inputs, tmp_path, where):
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
    merge_requests = check_snapshot((rendered.current / "status.json").read_bytes())
    (restored / "mr/open.json").write_text(json.dumps(merge_requests))
    return restored


def test_the_merge_request_snapshot_round_trips(rendered, tmp_path):
    restored = restore(rendered, tmp_path)
    served = rendered.served("merge_requests")
    assert read_merge_requests(restored / "mr") == served


def test_the_restored_input_renders_the_same_ideas_and_proposal_pages(
    rendered, tmp_path
):
    restored = restore(rendered, tmp_path)
    shutil.copytree(rendered.ccs / "in/repo/proposals", restored / "proposals")
    shutil.copy(rendered.ccs / "in/repo/mr/merged.tsv", restored / "mr")
    verified = tmp_path / "addresses"
    runner.verify_list(verified)
    runner.write_values(rendered.ccs / "state/values", restored, verified)
    out = tmp_path / "out"
    runner.render(rendered.lib / "releases/1", restored, out)

    ideas = rendered.page("ideas/index.html").replace("\n", "")
    up = r"icon-thumbs-up[^<]*</span> *<span[^>]*>7</span>"
    down = r"icon-thumbs-down[^<]*</span> *<span[^>]*>1</span>"
    assert re.search(f"{up}.*{down}", ideas), "an idea's votes do not show"
    assert (out / "ideas/index.html").read_text() == rendered.page("ideas/index.html")
    run("diff", "-r", out / "proposals", rendered.current / "proposals")


def test_no_link_inside_the_site_is_dead(tmp_path):
    site = shutil.copytree(DIST, tmp_path / "site")
    render(EXAMPLE, site)
    dead = []
    for page in site.rglob("*.html"):
        if page.is_relative_to(site / "templates"):
            continue
        for link in re.findall(r'(?:href|src)="([^"]*)"', page.read_text()):
            path, _, fragment = html.unescape(link).partition("#")
            path = path.partition("?")[0]
            if ":" in path or path.startswith("//"):
                continue
            target = site / unquote(path).lstrip("/") if path else page
            target = target / "index.html" if target.is_dir() else target
            if not target.is_file() or (
                fragment and f'id="{fragment}"' not in target.read_text()
            ):
                dead.append((page.relative_to(site).as_posix(), link))
    assert dead == []


def test_a_phone_keeps_the_donation_box_one_tap_away(tmp_path):
    render(EXAMPLE, tmp_path)
    page = (tmp_path / "proposals/example-funding.html").read_text()
    bar = page[page.index('<div class="bottom-bar"') : page.index("</main>")]
    assert words(bar) == "Raised 10 of 25 XMR 40% Contribute"
    assert 'popovertarget="summaryCard"' in bar
    assert "position:fixed" in rules(".bottom-bar")[0].split(";")
    css = next(DIST.glob("_astro/*.css")).read_text()
    phone = "@media screen and (width<1200px) and (height>=20rem)"
    assert phone + "{:root:has(.bottom-bar){--bottom-bar-height:4.25rem" in css
    box = page[page.index('<aside id="summaryCard"') : page.index("</aside>")]
    assert f">{A}</code>" in box and "/qr/" in box and "Open in wallet" in box


def test_each_template_of_the_guide_makes_a_listed_proposal(inputs, tmp_path):
    guide = html.unescape((DIST / "how-to-ccs/index.html").read_text())
    samples = re.findall("<pre><code>(---\n.*?)</code></pre>", guide, re.S)
    assert len(samples) == 3
    explained = re.findall(r"<dt[^>]*><code[^>]*>(\w+:)</code>", guide)
    for number, sample in enumerate(samples):
        assert re.findall(r"(?m)^\w+:", sample) == explained
        for field in ("title", "author", "amount", "  - name", "    funds"):
            sample = sample.replace(f"\n{field}:\n", f"\n{field}: 10000\n")
        sample = sample.replace("\ndate:\n", "\ndate: January 31, 2019\n")
        (inputs / f"proposals/guide-{number}.md").write_text(sample)
    render(inputs, tmp_path / "out")
    funding = words((tmp_path / "out/funding-required/index.html").read_text())
    assert funding.count("10000 10000 January 31, 2019 10000 XMR") == 2
    assert "Make a Monero Spaceship somekid January 31, 2019 10000 XMR" in funding
    for number, sample in enumerate(samples):
        page = (tmp_path / f"out/proposals/guide-{number}.html").read_text()
        assert page.count(">Unfinished<") == sample.count("- name:")


def test_the_ideas_list_leads_to_the_guide_which_first_names_the_rules():
    ideas = (TEMPLATES / "ideas.html").read_text()
    assert re.search('<a href="/how-to-ccs/"[^>]*>Submit Idea</a>', ideas)
    guide = (DIST / "how-to-ccs/index.html").read_text()
    named = guide.index('href="/what-is-ccs/#ccs-rules-and-expectations"')
    assert named < guide.index("<details")


def test_the_warning_about_addresses_stands_above_the_rules_of_each_group():
    page = (DIST / "what-is-ccs/index.html").read_text()
    start = page.index('id="ccs-rules-and-expectations"')
    above = words(page[start : page.index('class="section-tabs"')])
    assert "may NOT under any circumstances include a donation address" in above


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("proposals/example-funding.html", id="a proposal"),
        pytest.param("donate/index.html", id="the General Fund"),
    ],
)
def test_an_address_shows_as_text_a_qr_code_and_a_wallet_link(tmp_path, name):
    """The example gives the General Fund and the proposal one address."""
    render(EXAMPLE, tmp_path)
    page = (tmp_path / name).read_text()
    assert re.search(f'<code title="Monero address"[^>]*>{A}</code>', page)
    assert f'src="/qr/{A}.png"' in page and (tmp_path / f"qr/{A}.png").exists()
    assert re.search(f'<a href="monero:{A}"[^>]*>Open in wallet</a>', page)


def test_each_list_holds_every_proposal_of_its_stage_and_no_other(tmp_path):
    render(EXAMPLE, tmp_path)
    funding = "Example funding &amp; fees", "Example fully funded"
    lists = {
        "ideas": {"Example idea"},
        "funding-required": {*funding, "Example without an address"},
        "work-in-progress": {"Example work in progress"},
        "completed-proposals": {"Example completed"},
    }
    for name, titles in lists.items():
        page = (tmp_path / name / "index.html").read_text()
        assert set(re.findall('class="card-link"[^>]*>([^<]*)<', page)) == titles


def test_a_browser_without_popovers_shows_the_menu_and_the_donation_box():
    """Safari before 17 is one: it draws both in the page, and opens nothing."""
    css = next(DIST.glob("_astro/*.css")).read_text()
    without = r"@supports not selector\(:popover-open\)\{((?:[^{}]*\{[^{}]*\})*)\}"
    styles = "".join(re.findall(without, css))
    hidden = "".join(re.findall(r"([^{}]*)\{display:none\}", styles))
    for button in (".hamburger[", ".contribute-row[", "[popovertarget]", ".close["):
        assert button in hidden
    assert ".nav[" not in hidden and ".summary[" not in hidden
    drawer = r"@supports selector\(:popover-open\)\{\.summary[^{]*\.drawer\{"
    assert re.search(drawer, css)


@pytest.mark.parametrize(
    "name, said",
    [
        pytest.param(
            "example-funding",
            [
                "Funding Required Example funding & fees example October 10, 2026",
                "Raised 10 of 25 XMR 40% 3 contributions",
                "What An example proposal that still needs funding.",
            ],
            id="open",
        ),
        pytest.param(
            "example-funded",
            [
                "Funding Required Example fully funded",
                "Raised 30 of 30 XMR 100% Fully funded",
            ],
            id="fully funded",
        ),
        pytest.param(
            "example-no-address",
            ["Raised 0 of 15 XMR 0% Unavailable"],
            id="without an address",
        ),
        pytest.param(
            "example-progress",
            [
                "Work in Progress Example work in progress",
                "Completed 1 of 2 milestones",
                "Done part Finished",
                "Next part Unfinished",
            ],
            id="in progress",
        ),
        pytest.param(
            "example-completed",
            ["Completed Example completed", "Funded 9.9 XMR 30 contributions"],
            id="completed",
        ),
    ],
)
def test_a_proposals_page_says_how_far_it_is(tmp_path, name, said):
    render(EXAMPLE, tmp_path)
    page = (tmp_path / f"proposals/{name}.html").read_text()
    assert [text for text in said if text not in words(page)] == []
    offers = re.search('monero:|/qr/|popovertarget="summaryCard"', page)
    assert bool(offers) == (name == "example-funding")


@pytest.mark.parametrize("look", ["light", "dark"])
def test_text_stands_out_from_the_page_and_from_a_card(look):
    """By WCAG 2.2's formula, whose level AA asks for 4.5:1."""
    given = rf"--([a-z-]+):[^;]*--lightningcss-{look},#(\w+)\)"
    colours = dict(re.findall(given, "".join(rules(":root"))))

    def luminance(name):
        digits = colours[name] if len(colours[name]) == 6 else colours[name] * 2
        parts = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        red, green, blue = (
            part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
            for part in parts
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    texts = "heading-color text-primary text-secondary paragraph-main orange-text"
    pairs = [(text, on) for text in texts.split() for on in ("bg-color", "card-color")]
    pairs += [("paragraph-subtitle", "bg-color")]
    # the votes of an idea
    pairs += [("text-secondary", "secondary-button-color")]
    for text, ground in pairs:
        low, high = sorted([luminance(text), luminance(ground)])
        assert (high + 0.05) / (low + 0.05) >= 4.5, f"{text} on {ground}"


def test_an_address_shows_whole_and_one_click_selects_it():
    rule = rules("code")[0].split(";")
    assert {"user-select:all", "overflow-wrap:anywhere"} <= set(rule)
    assert not re.search("overflow:|overflow-x|white-space|block-size", ";".join(rule))


def test_each_picture_and_button_has_a_name_or_stays_silent(tmp_path):
    render(EXAMPLE, tmp_path)
    page = (tmp_path / "proposals/example-funding.html").read_text()
    pictures = [
        re.search(' alt(?:="([^"]*)")?', tag)[1]
        for tag in re.findall("<img [^>]*>", page)
    ]
    # the logo stands beside the site's name
    assert pictures == [None, "QR code for this Monero address"]
    buttons = [
        "".join(re.findall('aria-label="([^"]*)"', tag)) or words(text)
        for tag, text in re.findall("(<button [^>]*>)(.*?)</button>", page, re.S)
    ]
    assert buttons == ["Menu", "Close menu", "Close", "Contribute"]
    assert re.search('class="icon icon-user"(?![^>]*(?:role|aria-label)=)', page)


def test_a_screen_reader_hears_the_page_and_how_far_each_proposal_is(tmp_path):
    render(EXAMPLE, tmp_path)
    page = (tmp_path / "funding-required/index.html").read_text()
    assert '<html lang="en"' in page
    assert "<title>Funding Required | Monero CCS</title>" in page
    assert re.findall("<h1[^>]*>([^<]*)", page) == ["Funding Required"]
    assert [page.count(f"<{tag} ") for tag in ("header", "main")] == [1, 1]
    card = page[page.index("Example funding") : page.index("Example fully funded")]
    assert "Raised 10 of 25 XMR 40%" in words(card)
    assert re.search('<progress [^>]*aria-label="Funded" max="100" value="40"', card)


def test_a_keyboard_opens_and_leaves_the_menu_and_the_donation_box(tmp_path):
    """popover="auto" closes on Escape, and gives the focus back to its button."""
    render(EXAMPLE, tmp_path)
    page = (tmp_path / "proposals/example-funding.html").read_text()
    opened = set(re.findall('<button[^>]* popovertarget="([^"]*)"', page))
    boxes = re.findall('<(?:nav|aside) id="([^"]*)"[^>]* popover="auto"', page)
    assert opened == set(boxes) == {"primary-nav", "summaryCard"}
    assert re.search('<button[^>]* autofocus popovertarget="summaryCard"', page)
    menu = page[page.index('<nav id="primary-nav"') : page.index("</nav>")]
    assert menu.index("<a ") < menu.index("<button ")
    # closed, a popover shows nothing unless the site's own style overrides that
    assert "display" not in rules(".nav")[0]


def test_the_focus_always_shows_and_no_fixed_bar_covers_it():
    css = next(DIST.glob("_astro/*.css")).read_text()
    hidden = re.findall(r"([^{}]*)\{[^{}]*outline:(?:none|0)", css)
    # its outline goes round the whole card
    assert [selector.partition("[")[0] for selector in hidden] == [".card-link"]
    assert re.search(r"\.card-link[^{}]*:focus-visible:after\{[^}]*outline:2px", css)
    assert re.search(r"\.tab-input[^{}]*:focus-visible~[^{}]*\{outline:2px", css)
    bars = "var(--sticky-top) var(--bottom-bar-height,0)"
    assert f"scroll-padding-block:{bars}" in "".join(rules(":root"))
    assert "--sticky-top:5.5rem" in "".join(rules(":root"))
    assert re.search(r"\.skip-link[^{}]*:focus\{[^}]*transform:none", css)


def test_a_keyboard_passes_the_menu_and_the_text_in_a_few_presses(tmp_path):
    """A long text holds dozens of links, and each one costs a press."""
    render(EXAMPLE, tmp_path)
    for name in ("funding-required/index.html", "proposals/example-progress.html"):
        page = (tmp_path / name).read_text()
        first = re.search(r"<(?:a|button|input|summary)\b[^>]*>[^<]*", page)[0]
        assert 'href="#main"' in first and first.endswith("Skip to content")
        assert '<main id="main"' in page
    assert page.index('id="tab-1"') < page.index('class="prose"')
    assert not re.search("display|visibility", rules(".tab-input")[0])


def test_a_wallet_reads_each_proposal_as_ccs_back_gave_it(tmp_path):
    render(EXAMPLE, tmp_path)
    rows = json.loads((tmp_path / "index.php/projects").read_text())["data"]
    assert sorted((row["state"], row["title"]) for row in rows) == [
        ("COMPLETED", "Example completed"),
        ("FUNDING-REQUIRED", "Example fully funded"),
        ("FUNDING-REQUIRED", "Example funding &amp; fees"),
        ("FUNDING-REQUIRED", "Example without an address"),
        ("WORK-IN-PROGRESS", "Example work in progress"),
    ]
    funding = next(row for row in rows if row["address"])
    known = {
        "address": A,
        "author": "example",
        "contributions": 3,
        "date": "October 10, 2026",
        "percentage_funded": 40,
        "raised_amount": 10,
        "state": "FUNDING-REQUIRED",
        "target_amount": 25,
        "title": "Example funding &amp; fees",
    }
    assert {name: funding.get(name) for name in known} == known
    whole = funding["contributions"], funding["percentage_funded"]
    assert all(isinstance(number, int) for number in whole)
