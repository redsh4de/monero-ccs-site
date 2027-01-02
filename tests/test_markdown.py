"""Proposal Markdown can only become a small, fixed set of HTML."""

import re
import resource
import unicodedata
import urllib.parse
from pathlib import Path
from html.parser import HTMLParser

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from checks.addresses import BIDI_CONTROLS, is_checksummed
from checks.markup import shows_image
from render import bodies
from render.inputs import REPO
from signing import GENERAL_FUND as ADDRESS

# fmt: off
# what markdown-it renders, and the raw tags a proposal may use
ALLOWED_TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
    "em", "strong", "s", "code", "pre", "blockquote", "a",
    "ul", "ol", "li",
    "table", "thead", "tbody", "tr", "th", "td",
    "section", "sup",  # footnotes
    "details", "summary", "img",
}
# fmt: on
ALLOWED_ATTRIBUTES = {"href", "class", "id", "src", "alt", "loading", "start"}
SAFE_SCHEMES = {"", "http", "https", "mailto"}
COMMIT = "0123456789abcdef0123456789abcdef01234567"
UPLOAD = "0123456789abcdef0123456789abcdef"
SHOWN = f"https://repo.getmonero.org/o/r/-/raw/{COMMIT}/i.png"

KNOWN_ATTACKS = {
    "script tag": "<script>alert(1)</script>",
    "event handler": "<img src=x onerror=alert(1)>",
    "inline style": '<p style="color: red">x</p>',
    "javascript link": "[x](javascript:alert(1))",
    "javascript link with a tab": "[x](java\tscript:alert(1))",
    "javascript link as an entity": "[x](&#106;avascript:alert(1))",
    "data link": "[x](data:text/html,x)",
    "remote image": "![x](https://example.com/i.png)",
    "listed image": f"![x]({SHOWN})",
    "link title": '[x](https://example.com "title")',
    "table alignment": "| a |\n|:-:|\n| 1 |",
    "address": ADDRESS,
    "address split by markup": f"{ADDRESS[:47]}**{ADDRESS[47:]}**",
    "address in a link": f"[explorer](https://example.com/{ADDRESS})",
    "address as entities": "".join(f"&#{ord(char)};" for char in ADDRESS),
    "address in a link title": f'[x](https://example.com "{ADDRESS}")',
    "standard address": "44AFFq5kSiGBoZ4NMDwYtN18obc8AemS33DBLWs3H7otXft3XjrpDtQGv7SqSsaBYBb98uNbr2VBBEt7f2wfn3RVGQBEP3A",
    "integrated address": "4Lf7RbhHWPr3vR9P9DkWV5iT1CVYRZYFdYLEHCbT69cJ4snjCkNKqn6h3UPn6DBQQajGoJSRT9R8Kj54hyGzfGF4B9LrZRezXk6NTdEmqH",
    "address mistyped": ADDRESS[:-1] + "4",
    "part of an address": ADDRESS[:90],
    "address split by a zero-width space": (
        f"{ADDRESS[:47]}\N{ZERO WIDTH SPACE}{ADDRESS[47:]}"
    ),
    "address in groups": " ".join(ADDRESS[i : i + 4] for i in range(0, 95, 4)),
    "address split across paragraphs": f"{ADDRESS[:47]}\n\n{ADDRESS[47:]}",
    "address in an image's alt": f"{ADDRESS[:47]}\n\n![{ADDRESS[47:]}]({SHOWN})",
    "address around an image": f"{ADDRESS[:47]}![x-]({SHOWN}){ADDRESS[47:]}",
    "address across a list number": "{}\n\n29. {}".format(*ADDRESS.split("29", 1)),
    "address across a later number": "1. {}\n2. {}".format(*ADDRESS.split("2", 1)),
}
# fmt: off
SYNTAX = [
    "**", "~~", "`", "```\n", "    ", "> ", "- ", "\n", "\n\n", "[^1]", "[^1]: ",
    "<details>", "</details>", "<summary>", "<sup>", "<!--", "-->",
    ADDRESS[:47], ADDRESS[47:],
]
# fmt: on
proposals = st.lists(
    st.sampled_from([*KNOWN_ATTACKS.values(), *SYNTAX]) | st.text(max_size=3)
).map("".join)


class Page(HTMLParser):
    """What a browser makes of some HTML: its tags, attributes, links, text."""

    def __init__(self, html):
        super().__init__()
        self.tags = set()
        self.attributes = set()
        self.links = []
        self.sources = []
        self.text = ""
        # with each alt text, as a screen reader reads it
        self.read_out = ""
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        for name, value in attrs:
            self.attributes.add(name)
            if name == "href":
                self.links.append(value)
            elif name == "src":
                self.sources.append(value)
            elif name == "alt":
                self.read_out += value
            elif name == "start":
                self.handle_data(value)

    def handle_data(self, data):
        self.text += data
        self.read_out += data


def shows_address(text):
    """Whether a visitor could copy an address out of the text.

    Copying drops format characters and combining marks, and a wallet may drop spaces.
    """
    visible = "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Mn"))
    return bool(re.search(r"[1-9A-HJ-NP-Za-km-z]{90,}", visible)) or ADDRESS in "".join(
        visible.split()
    )


def assert_safe(markdown):
    page = Page(bodies.render(markdown))
    assert page.tags <= ALLOWED_TAGS
    assert page.attributes <= ALLOWED_ATTRIBUTES
    assert {urllib.parse.urlsplit(link).scheme for link in page.links} <= SAFE_SCHEMES
    assert not shows_address(page.text)
    assert not any(shows_address(link) for link in page.links)
    assert all(shows_image(source) for source in page.sources)
    assert not shows_address(page.read_out)


def test_a_heading_has_the_id_that_links_to_it_name():
    assert '<h2 id="total-costs">' in bodies.render("## Total costs")


@pytest.mark.parametrize(
    "written, leads_to",
    [
        ("#Total-Costs", "#total-costs"),
        ("www.example.com/A", "https://www.example.com/A"),
        (f"/uploads/{UPLOAD}/a.pdf", f"{REPO}/uploads/{UPLOAD}/a.pdf"),
    ],
)
def test_a_link_reaches_what_its_author_meant(written, leads_to):
    assert f'<a href="{leads_to}">x</a>' in bodies.render(f"[x]({written})")


def test_an_image_dropped_into_a_merge_request_shows():
    page = bodies.render(f"![plan](/uploads/{UPLOAD}/plan.png)")
    assert f'<img src="{REPO}/uploads/{UPLOAD}/plan.png"' in page


@pytest.mark.parametrize(
    "written, shown",
    [
        ("# Plan\n### Costs", '<h1 id="plan">Plan</h1>\n<h3 id="costs">Costs</h3>'),
        ("**bold** and *slanted*", "<strong>bold</strong> and <em>slanted</em>"),
        ("~~old price~~", "<s>old price</s>"),
        ("5. five", '<ol start="5">\n<li>five</li>'),
        ("- outer\n  - inner", "<li>outer\n<ul>\n<li>inner</li>\n</ul>\n</li>"),
        (
            "|a|b|\n|:-:|-:|\n|c|d|",
            '<td class="align-center">c</td>\n<td class="align-right">d</td>',
        ),
        ("> said", "<blockquote>\n<p>said</p>\n</blockquote>"),
        ("```\na  b\n c\n```", "<pre><code>a  b\n c\n</code></pre>"),
        ("one  \ntwo\\\nthree", "<p>one<br />\ntwo<br />\nthree</p>"),
        ("One.\nTwo.", "<p>One.\nTwo.</p>"),
        ("- [x] report sent", "<li>[x] report sent</li>"),
    ],
    ids="headings bold-and-italics struck-through numbered-from-5 nested-lists table"
    " quotation code line-breaks one-paragraph ticked".split(),
)
def test_the_usual_markdown_shows_as_formatted_text(written, shown):
    assert shown in bodies.render(written)


def test_a_footnote_shows_at_the_end_and_links_both_ways():
    page = Page(bodies.render("cost[^1]\n\n[^1]: in 2026\n\nThe end."))
    assert page.links == ["#fn1", "#fnref1"]
    assert page.text.index("The end.") < page.text.index("in 2026")


@pytest.mark.parametrize(
    "target, works",
    [
        ("https://example.org/", True),
        ("http://example.org/", True),
        ("mailto:alice@example.org", True),
        ("monero:?tx_amount=5", False),
        ("javascript:alert(1)", False),
        ("data:text/html,hello", False),
        ("irc://irc.libera.chat/#ccs", False),
    ],
)
def test_only_a_link_to_the_web_or_to_mail_works(target, works):
    page = Page(bodies.render(f"[press here]({target})"))
    assert page.links == [target] * works and "press here" in page.text


@pytest.mark.parametrize(
    "written",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        '<iframe src="https://evil.example"></iframe>',
        '<form><input name="seed"></form>',
        '<p style="color: red">red</p>',
        '<a href="https://evil.example">x</a>',
        "<strong>bold</strong>",
    ],
    ids="script img iframe form p a strong".split(),
)
def test_any_other_html_shows_as_its_characters(written):
    page = Page(bodies.render(written))
    assert page.text.strip() == written
    assert page.tags <= {"p"} and not page.attributes


def test_every_mark_that_reorders_text_is_dropped_and_no_other():
    marks = [
        "ARABIC LETTER MARK",
        *(f"{side} MARK" for side in ("LEFT-TO-RIGHT", "RIGHT-TO-LEFT")),
        *(
            f"{side} {kind}"
            for side in ("LEFT-TO-RIGHT", "RIGHT-TO-LEFT")
            for kind in ("EMBEDDING", "OVERRIDE", "ISOLATE")
        ),
        "POP DIRECTIONAL FORMATTING",
        "FIRST STRONG ISOLATE",
        "POP DIRECTIONAL ISOLATE",
    ]
    assert BIDI_CONTROLS.keys() == {ord(unicodedata.lookup(mark)) for mark in marks}


def test_a_run_whose_number_no_address_holds_is_no_address():
    """Its second block of 11 characters is 2**64, one more than 8 bytes hold."""
    assert not is_checksummed("4" + "1" * 10 + "jpXCZedGfVR" + "1" * 73)


def test_a_transactions_hex_shows():
    transaction = "123456789abcdef" * 8
    assert transaction in bodies.render(transaction)


@pytest.mark.parametrize("markdown", KNOWN_ATTACKS.values(), ids=KNOWN_ATTACKS.keys())
def test_known_attack_renders_safely(markdown):
    assert_safe(markdown)


@settings(max_examples=500)
@given(proposals)
def test_any_mix_of_attacks_renders_safely(markdown):
    assert_safe(markdown)


@pytest.mark.parametrize(
    "block",
    [
        pytest.param(f"{ADDRESS}\n", id="a paragraph"),
        pytest.param(f"# {ADDRESS}\n", id="a heading"),
        pytest.param(f"[x](https://repo.getmonero.org/{ADDRESS})\n", id="a link"),
        pytest.param(f"<details>{ADDRESS}</details>\n", id="raw HTML"),
        pytest.param(f'See <a href="{ADDRESS}">x</a>\n', id="a tag shown as text"),
        pytest.param(f"```\n{ADDRESS}\n```\n", id="code"),
        pytest.param(f"![{ADDRESS}]({SHOWN})\n", id="a shown image's alt text"),
        pytest.param(
            f"![x](https://user-images.githubusercontent.com/{ADDRESS}.png)\n",
            id="a shown image's URL",
        ),
    ],
)
def test_only_the_block_that_shows_an_address_is_removed(block):
    page = bodies.render(f"Kept text.\n\n{block}")
    assert "Kept text." in page and "[address removed]" in page and ADDRESS not in page


@pytest.mark.parametrize(
    "url",
    [
        f"https://repo.getmonero.org/monero-project/ccs/-/raw/{COMMIT}/d/-/a.webp",
        f"https://REPO.getmonero.org/o/r.js/-/raw/{COMMIT}/b.GIF",
        "https://user-images.githubusercontent.com/1/2-x.JPEG",
        f"https://repo.getmonero.org/o/r/uploads/{UPLOAD}/plan.png",
        f"https://repo.getmonero.org/-/project/54/uploads/{UPLOAD}/plan.png",
    ],
)
def test_an_image_fixed_to_a_commit_or_an_upload_shows(url):
    assert shows_image(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://user-images.githubusercontent.com/1/a.png",
        "https://user-images.githubusercontent.com.evil.example/1/a.png",
        "https://user@user-images.githubusercontent.com/1/a.png",
        "https://user-images.githubusercontent.com:8443/1/a.png",
        "https://user-images.githubusercontent.com:x/1/a.png",
        "https://user-images.githubusercontent.com:/1/a.png",
        "https://user-images.githubusercontent.com/1/a.png?raw=true",
        "https://user-images.githubusercontent.com/1/a.png#x",
        "https://user-images.githubusercontent.com/1/a.svg",
        "https://i.ibb.co/a.png",
        "https://repo.getmonero.org/o/r/-/raw/main/a.png",
        f"https://repo.getmonero.org/o/r/-/raw/main/d/-/raw/{COMMIT}/a.png",
        f"https://repo.getmonero.org/g/s/r/-/raw/{COMMIT}/a.png",
        f"https://repo.getmonero.org/o/r/-/raw/{COMMIT}/../../../p/-/raw/main/a.png",
        f"https://repo.getmonero.org/o/r/-/raw/{COMMIT}/%2e%2e/a.png",
        f"https://repo.getmonero.org/o/r/-/blob/{COMMIT}/a.png",
        f"https://raw.githubusercontent.com/o/r/{COMMIT}/a.png",
        f"https://github.com/o/r/raw/{COMMIT}/a.png",
        "https://repo.getmonero.org/o/r/uploads/a.png",
        f"https://repo.getmonero.org/o/r/uploads/{UPLOAD}/../a.png",
        "/a.png",
    ],
)
def test_any_other_image_stays_a_link(url):
    assert not shows_image(url)


def test_an_image_that_may_show_shows_inline():
    page = bodies.render(f'![Index page]({SHOWN} "a title")')
    assert f'<img src="{SHOWN}" alt="Index page" loading="lazy"' in page
    assert "title" not in page and "Image:" not in page


def test_a_shown_image_keeps_its_alt_text_as_checked():
    page = bodies.render(rf"![Monero &amp; Tor, my\_shot]({SHOWN})")
    assert 'alt="Monero &amp; Tor, my_shot"' in page


def test_an_image_inside_a_link_shows_inside_that_link_only():
    page = bodies.render(f"[![logo]({SHOWN})](https://getmonero.org)")
    assert page.count("<a ") == 1 and "<img " in page


def test_any_other_image_becomes_a_link_named_by_its_text_as_shown():
    page = bodies.render(r"![A \[v2\] *logo* &amp; more](https://example.com/i.png)")
    assert ">Image: A [v2] logo &amp; more</a>" in page and "<img" not in page


def test_a_body_whose_cells_grow_past_its_memory_shows_a_notice():
    """markdown-it fills each row of a table with the header's cells."""
    table = "|" + "a|" * 1000 + "\n|" + "-|" * 1000 + "\n" + "x\n" * 1000
    assert bodies.render(table) == bodies.TOO_LONG
    used = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
    assert used < 2 * bodies.BODY_MEMORY


def test_a_body_that_takes_too_long_shows_a_notice(monkeypatch):
    """Each place an address could start is checked, and here the limit is 1 s."""
    monkeypatch.setattr(bodies, "BODY_SECONDS", 1)
    assert bodies.render("4 8 " * 24_000) == bodies.TOO_LONG


def test_a_body_the_parser_fails_on_shows_a_notice(monkeypatch):
    """As ^[[^1]]\n[^1]:[^1] fails the footnote plugin: one proposal never stops all."""
    monkeypatch.setattr(bodies, "to_html", lambda markdown: 1 / 0)
    assert bodies.render("x") == bodies.TOO_LONG


def test_a_body_over_its_cap_shows_a_notice():
    assert bodies.render("word " * 20_001) == bodies.TOO_LONG


def test_a_body_whose_footnotes_grow_past_the_cap_shows_a_notice():
    footnotes = "[^a]" * 24_000 + "\n\n[^a]: x\n"
    assert bodies.render(footnotes) == bodies.TOO_LONG


def test_a_failed_image_shows_no_alt_text():
    """No check reads a page with only some of its alt texts."""
    assert "font-size: 0;" in Path("src/components/ui/Prose.astro").read_text()
