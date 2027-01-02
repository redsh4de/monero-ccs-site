"""A rendered page shows no address but its own, however written."""

import base64
import html
import json
import random
import tracemalloc

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from checks import addresses, qr
from checks.common import Reject
from checks.site import check_site
from render import render
from markupsafe import Markup

LISTED = "8" + "A" * 94
ANOTHER = "8" + "C" * 94
FUND = "4" + "D" * 94
VALUE = "proposal {} raised=0 contributions=0 address={}\n"
UNLISTED = "4" + "B" * 94
INTEGRATED = "4Lf7RbhHWPr3vR9P9DkWV5iT1CVYRZYFdYLEHCbT69cJ4snjCkNKqn6h3UPn6DBQQajGoJSRT9R8Kj54hyGzfGF4B9LrZRezXk6NTdEmqH"
CHECKSUMMED = "44AFFq5kSiGBoZ4NMDwYtN18obc8AemS33DBLWs3H7otXft3XjrpDtQGv7SqSsaBYBb98uNbr2VBBEt7f2wfn3RVGQBEP3A"
HIDDEN = {
    "as text": f"<p>{UNLISTED}</p>",
    "in a link": f'<a href="https://example.com/{UNLISTED}">x</a>',
    "as entities": "<p>" + "".join(f"&#{ord(c)};" for c in UNLISTED) + "</p>",
    "split by a zero-width space": (
        f"<p>{UNLISTED[:47]}\N{ZERO WIDTH SPACE}{UNLISTED[47:]}</p>"
    ),
    "split by a combining mark": (
        f"<p>{UNLISTED[:47]}\N{COMBINING GRAPHEME JOINER}{UNLISTED[47:]}</p>"
    ),
    "integrated, split by a space": f"<p>{INTEGRATED[:53]} {INTEGRATED[53:]}</p>",
    "split by a tag": f"<p>{UNLISTED[:47]}<b>{UNLISTED[47:]}</b></p>",
    "right after a listed one": f"<p>{LISTED}<b>{UNLISTED}</b></p>",
    "split by hidden 0s": "<p>"
    + "<i hidden>0</i>".join(CHECKSUMMED[i : i + 20] for i in range(0, 95, 20)),
    "split by tags holding an encoded <": "<p>"
    + '<b title="&lt;"></b>'.join(CHECKSUMMED[i : i + 19] for i in range(0, 95, 19)),
}


def site(tmp_path, page, body=""):
    """Return a rendered site whose one page is `page`, and the render's input.

    BODY in `page` stands for `body`, a proposal's own text.
    """
    folder = tmp_path / "site"
    name = "proposals/example.html"
    (folder / name).parent.mkdir(parents=True)
    before, _, after = page.partition("BODY")
    (folder / name).write_text(before + body + after)
    span = [len(before), len(before) + len(body)]
    (tmp_path / "site.spans").write_text(json.dumps({name: span}))
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    code = base64.b64encode(bytes(56)).decode()
    signed = f"{LISTED} {code}\n{ANOTHER} {code}\ngeneral-fund {FUND} {code}\n"
    (in_dir / "addresses").write_text(signed)
    values = f"{VALUE.format('example', LISTED)}{VALUE.format('another', ANOTHER)}"
    (in_dir / "values").write_text(values)
    return folder, in_dir


def test_a_page_that_shows_its_own_address_passes(tmp_path):
    page = f'<p>{LISTED}</p><img src="/qr/{LISTED}.png"><button>Copy</button>'
    check_site(*site(tmp_path, page))


@pytest.mark.parametrize("page", HIDDEN.values(), ids=HIDDEN.keys())
def test_unlisted_address_is_refused(tmp_path, page):
    with pytest.raises(Reject, match="not its own address"):
        check_site(*site(tmp_path, page))


@pytest.mark.parametrize("address", [ANOTHER, FUND])
def test_the_listed_address_of_another_page_is_refused(tmp_path, address):
    with pytest.raises(Reject, match="not its own address"):
        check_site(*site(tmp_path, f"<p>{address}</p>"))


@pytest.mark.parametrize(
    "name, address, passes",
    [
        ("donate/index.html", FUND, True),
        ("donate/index.html", LISTED, False),
        ("index.html", FUND, False),
        ("index.php/projects", LISTED, True),
        ("index.php/projects", FUND, False),
    ],
)
def test_only_the_donate_page_shows_the_general_fund(tmp_path, name, address, passes):
    folder, in_dir = site(tmp_path, "")
    (folder / name).parent.mkdir(exist_ok=True)
    (folder / name).write_text(json.dumps(address))
    if passes:
        check_site(folder, in_dir)
    else:
        with pytest.raises(Reject, match="not its own address"):
            check_site(folder, in_dir)


def test_a_second_spelling_of_a_proposals_name_takes_no_address_from_it(tmp_path):
    """The render reads only the name as collect.py spells it."""
    folder, in_dir = site(tmp_path, f"<p>{LISTED}</p>")
    with open(in_dir / "values", "a") as values:
        values.write(VALUE.format("ex%61mple", "-"))
    check_site(folder, in_dir)


def test_a_qr_code_of_another_address_is_refused(tmp_path):
    """The signed list holds each address's code, so the check draws it again."""
    folder, in_dir = site(tmp_path, "")
    (folder / "qr").mkdir()
    own = [[False] * 21] * 21
    (folder / f"qr/{LISTED}.png").write_bytes(qr.png(own))
    check_site(folder, in_dir)
    other = [[True] * 21, *own[1:]]
    (folder / f"qr/{LISTED}.png").write_bytes(qr.png(other))
    with pytest.raises(Reject, match="is not the QR code of a listed address"):
        check_site(folder, in_dir)


def test_only_a_proposals_page_has_a_text_that_links_anywhere(tmp_path):
    folder, in_dir = site(tmp_path, "")
    page = '<a href="https://evil.example/">x</a>'
    (folder / "index.html").write_text(page)
    (tmp_path / "site.spans").write_text(json.dumps({"index.html": [0, len(page)]}))
    with pytest.raises(Reject, match="index.html links where it may not"):
        check_site(folder, in_dir)


ELSEWHERE = [
    "https://evil.example/",
    "//evil.example/",
    "/\\evil.example",
    "http:evil.example",
    "/&#9;/evil.example",
    "https://getmonero.org(@evil.example",
    f"monero:{UNLISTED[:40]}",
    f"monero:{LISTED}?a=1",
]
LEAVING = [f'<a href="{url}">x</a>' for url in ELSEWHERE] + [
    '<img src="//evil.example/a.png">',
    '<img src="/proposals/example.html">',
    f'<img src="/qr/%38{LISTED[1:]}.png">',
    '<link rel="preconnect" href="https://getmonero.org">',
    '<meta property="og:image" content="https://evil.example/a.png">',
]


@pytest.mark.parametrize("page", LEAVING)
def test_a_link_that_leaves_the_site_is_refused(tmp_path, page):
    with pytest.raises(Reject, match="links where it may not"):
        check_site(*site(tmp_path, page))


@pytest.mark.parametrize(
    "src, passes",
    [
        ("https://user-images.githubusercontent.com/1/i.png", True),
        ("https://example.com/i.png", False),
        ("https://raw.githubusercontent.com/o/r/main/i.png", False),
    ],
)
def test_a_proposal_body_shows_only_the_images_the_render_shows(tmp_path, src, passes):
    body = f'<p><img src="{src}" alt="x" loading="lazy"></p>'
    if passes:
        check_site(*site(tmp_path, "BODY", body))
    else:
        with pytest.raises(Reject, match="image"):
            check_site(*site(tmp_path, "BODY", body))


@pytest.mark.parametrize(
    "page",
    [
        "<!--><a href=x>",
        "<script>",
        '<img srcset="/a.png 1x, https://evil.example/b.png 2x">',
        '<ol type="A"><li>x</li></ol>',
        '<ol><li value="4">x</li></ol>',
        '<input type="image" src="/a.png">',
        '<meta name="og:image" content="https://evil.example/a.png">',
        '<meta property="og:image" property="og:title" content="//evil.example/a.png">',
    ],
)
def test_markup_that_could_hide_a_link_is_refused(tmp_path, page):
    with pytest.raises(Reject, match="holds"):
        check_site(*site(tmp_path, page))


def test_json_is_read_value_by_value(tmp_path):
    """As its readers take it: an address split across two values shows nowhere."""
    folder, in_dir = site(tmp_path, "")
    split = {"title": f"{CHECKSUMMED[:47]} {CHECKSUMMED[47:94]}", "A": "&#x202E;"}
    (folder / "status.json").write_text(json.dumps(split))
    check_site(folder, in_dir)
    (folder / "status.json").write_text(json.dumps({"title": CHECKSUMMED}))
    with pytest.raises(Reject, match="status.json shows"):
        check_site(folder, in_dir)


def test_json_nested_past_pythons_recursion_limit_is_refused(tmp_path):
    folder, in_dir = site(tmp_path, "")
    (folder / "status.json").write_text("[" * 100_000 + "]" * 100_000)
    with pytest.raises(Reject, match="status.json isn't JSON"):
        check_site(folder, in_dir)


@pytest.mark.parametrize(
    "page",
    ['<p title="a&gt6b">x</p>', '<p title="a&gt6b;">x</p>'],
)
def test_an_ampersand_a_browser_could_read_otherwise_is_refused(tmp_path, page):
    """It starts no reference that ends in ; and names a character."""
    with pytest.raises(Reject, match="an & that starts no character"):
        check_site(*site(tmp_path, page))


def test_a_name_holding_an_unlisted_address_is_refused(tmp_path):
    folder, in_dir = site(tmp_path, "")
    (folder / f"proposals/{UNLISTED}.html").write_text("")
    with pytest.raises(Reject, match="a name shows"):
        check_site(folder, in_dir)


def test_a_feed_is_read_as_its_reader_decodes_it(tmp_path):
    """The XML, then the description's HTML: the & is all that splits this one."""
    folder, in_dir = site(tmp_path, "")
    split = f"{CHECKSUMMED[:47]}&amp;amp;{CHECKSUMMED[47:]}"
    (folder / "feed.xml").write_text(f"<rss><description>{split}</description></rss>")
    with pytest.raises(Reject, match="feed.xml shows"):
        check_site(folder, in_dir)


def test_a_bidi_control_is_refused(tmp_path):
    with pytest.raises(Reject, match="holds a bidi control"):
        check_site(*site(tmp_path, "<p>&#x202E;</p>"))


def test_a_bidi_control_a_feed_reader_decodes_twice_is_refused(tmp_path):
    folder, in_dir = site(tmp_path, "")
    feed = "<rss><description>&amp;#x202E;</description></rss>"
    (folder / "feed.xml").write_text(feed)
    with pytest.raises(Reject, match="holds a bidi control"):
        check_site(folder, in_dir)


def test_what_a_proposal_says_and_the_sites_own_links_pass(tmp_path):
    page = (
        '<!doctype html><meta property="og:title" content="See https://evil.example">'
        f'<a href="monero:{LISTED}">x</a><a href="https://getmonero.org/">x</a>'
        '<div class="prose">BODY</div>'
        '<p>https://evil.example</p><a href="/ideas/">x</a><a href="#top">x</a>'
    )
    body = '<div><a href="https://evil.example">x</a></div>'
    check_site(*site(tmp_path, page, body=body))


@pytest.mark.parametrize(
    "page",
    [
        pytest.param(
            '<div class="prose">BODY</div><a href="https://evil.example">x</a>',
            id="after the text",
        ),
        pytest.param(
            '<div class="card prose"><a href="https://evil.example">x</a></div>BODY',
            id="before the text",
        ),
    ],
)
def test_a_link_outside_a_proposals_text_is_checked(tmp_path, page):
    with pytest.raises(Reject, match="links where it may not"):
        check_site(*site(tmp_path, page, body="<p>x</p>"))


@given(st.text("&#;x0123456789abcdefABlgtampnoi <>\N{ZERO WIDTH SPACE}", max_size=40))
@example("&lt &notit; &#x41; &#128; &#x110000; a&amp;b")
def test_the_check_decodes_a_page_as_html_unescape_does(page):
    """So each character keeps its place, which the render's own check needs."""
    text, where = addresses.decoded(page)
    assert text == html.unescape(page) and len(where) == len(text)


def test_a_listed_address_stays_when_the_data_beside_it_is_left_out(tmp_path):
    """Its wallet link and the data after it end with an address the list lacks."""
    listed, data = "4" + "A" * 34 + CHECKSUMMED[:60], CHECKSUMMED[60:]
    (tmp_path / "page.html").write_text("<p>[[ link ]][[ data ]]</p>")
    run = render.Render()
    template = render.templates(tmp_path, ["page"])["page"]
    values = {"link": f"monero:{listed}", "data": data}
    text, _ = run.fill(template, values, listed)
    assert text == f"<p>monero:{listed}</p>"


def test_a_value_that_shows_an_unlisted_address_beside_a_listed_one_is_left_out(
    tmp_path,
):
    listed = "4" + "A" * 34 + CHECKSUMMED[:60]
    (tmp_path / "page.html").write_text("<p>[[ value ]]</p>")
    run = render.Render()
    template = render.templates(tmp_path, ["page"])["page"]
    value = f"monero:{listed} {CHECKSUMMED}"
    text, _ = run.fill(template, {"value": value}, listed)
    assert text == "<p></p>"


def kept(*texts: str) -> str:
    return render.kept(["<p>", *map(Markup, texts), "</p>"], set(), 1)[0]


def test_only_the_values_at_an_addresss_ends_are_left_out():
    """What lies between two hostile titles is another person's."""
    assert kept("K" * 50, "Bob", "K" * 50) == "<p>Bob</p>"


def test_values_that_join_into_one_address_after_another_all_go(monkeypatch):
    texts = ["K" * 50, "-" + "K" * 45, "K" * 45 + "-", "K" * 50, "-an idea"]
    assert kept(*texts) == "<p>-an idea</p>"
    monkeypatch.setattr(render, "PASSES", 1)
    assert kept(*texts) == "<p></p>"


def test_a_run_of_a_million_digits_is_read_in_little_memory():
    """Cutting listed addresses out of it copies no window of it."""
    digits = "".join(random.Random(1).choices("1235679", k=1_000_000))
    tracemalloc.start()
    list(addresses.unlisted(digits, {CHECKSUMMED}))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 100_000_000
