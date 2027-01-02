"""The rendered site, where each page may show its own donation address only."""

import html
import json
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

from checks import address_list, qr
from checks.addresses import BIDI_CONTROLS, unlisted
from checks.common import JSON_ERRORS, Reject
from checks.markup import BINARY_SUFFIXES, loose_ampersand, read_names, shows_image
from checks.values import VALUE


ELEMENTS = set(
    "a article aside blockquote body br button code dd details div dl dt em"
    " figcaption figure footer h1 h2 h3 h4 h5 h6 head header hr html img input"
    " label li link main meta nav ol p pre progress s section span strong summary"
    " sup table tbody td th thead title tr ul".split()
)
ATTRIBUTES = set(
    "alt as autofocus charset checked class content crossorigin decoding disabled"
    " fetchpriority for height href id lang loading max name open popover"
    " popovertarget popovertargetaction property rel role sizes src start target"
    " title type value width".split()
)
SPACE = "[\t\n\f\r ]"
# double-quoted values only, so a browser reads each tag as these rules do
PLAIN_TAG = re.compile(
    rf"(?i:<!doctype html>)|</?([a-z][a-z0-9]*)((?:{SPACE}+[a-z][a-z0-9-]*"
    rf'(?:="[^"<>]*")?)*){SPACE}*/?>'
)
ATTRIBUTE = re.compile(r'([a-z][a-z0-9-]*)(?:="([^"<>]*)")?')
OPEN_NAMES = ("aria-", "data-")
# on any other element, these set what a list's markers show, or fetch an image
PLACES = {"start": {"ol"}, "type": {"button", "input", "link"}, "value": {"progress"}}
PLACES["src"] = {"img"}
META = {("name", n) for n in ("description", "viewport", "twitter:card")}
META |= {("property", "og:" + n) for n in "description image site_name title".split()}
URL_PART = r"[A-Za-z0-9._~%!$&'()*+,;=:@/?#-]*"
LINK = re.compile(
    rf"|#{URL_PART}|/(?!/){URL_PART}"
    rf"|(?:https|irc)://([a-z0-9.-]+)(?:[/?#]{URL_PART})?|monero:(\w+)"
)
# an image of the release, whose name no page can take
ASSET = re.compile(r"/_astro/[\w.-]+")
# what nginx.conf serves as JSON, which a reader reads value by value
JSON_SERVED = re.compile(r"[^/]+\.json|index\.php/projects")


def json_texts(value: object) -> Iterator[str]:
    """Yield each key, string and number in a JSON value, as a reader takes them."""
    if isinstance(value, dict):
        value = [*value, *value.values()]
    if isinstance(value, list):
        for item in value:
            yield from json_texts(item)
    elif value is not None:
        yield str(value)


def read_json(name: str, page: str) -> list[str]:
    """Return every text in a served JSON file."""
    try:
        return list(json_texts(json.loads(page)))
    except JSON_ERRORS:
        raise Reject(f"site: {name} isn't JSON") from None


def check_markup(
    name: str, page: str, hosts: set[str], own: set[str], body: range
) -> None:
    """Refuse a page that is not plain, or that links where it may not.

    A tag that starts in `body`, the proposal's own text, may link anywhere. A
    template can hide a link from check_build, but not from this check.
    """
    if re.search("[<>]", PLAIN_TAG.sub("", page)):
        raise Reject(f"site: {name} holds a < or > outside a plain tag")
    for tag in PLAIN_TAG.finditer(page):
        element, attributes = tag.groups()
        if element is None:
            continue
        pairs = ATTRIBUTE.findall(attributes)
        check_tag(name, element, pairs)
        if tag.start() not in body:
            check_tag_links(name, element, pairs, hosts, own)
        elif element == "img":
            src = html.unescape(dict(pairs).get("src", ""))
            if not shows_image(src):
                raise Reject(
                    f"site: {name} shows an image from where it may not: {src[:80]}"
                )


def check_tag(name: str, element: str, pairs: list[tuple[str, str]]) -> None:
    """Refuse an element, an attribute or a meta tag the site never writes."""
    odd = [a for a, _ in pairs if a not in ATTRIBUTES and a[:5] not in OPEN_NAMES]
    odd += [a for a, _ in pairs if element not in PLACES.get(a, {element})]
    if len(dict(pairs)) < len(pairs):
        raise Reject(f"site: {name} holds <{element}> with an attribute twice")
    if element == "meta":
        kinds = [(a, v) for a, v in pairs if a in ("name", "property")]
        odd += [f"{a}={v}" for a, v in kinds if (a, v) not in META]
    if element not in ELEMENTS or odd:
        raise Reject(f"site: {name} holds <{' '.join([element, *odd])}>")


def check_tag_links(
    name: str,
    element: str,
    pairs: list[tuple[str, str]],
    hosts: set[str],
    own: set[str],
) -> None:
    """Refuse a link off the site, unless it goes to a listed host or its own wallet."""
    named = dict(pairs)
    links = [v for a, v in pairs if a in ("href", "src")]
    if named.get("property") == "og:image":
        links.append(named.get("content", ""))
    # a browser fetches what other elements name without a click
    allowed = {None, *hosts} if element in ("a", "meta") else {None}
    qr_codes = {f"/qr/{address}.png" for address in own}
    for url in map(html.unescape, links):
        link = LINK.fullmatch(url)
        goes = link and link[1] in allowed and link[2] in {None, *own}
        shows = element != "img" or url in qr_codes or ASSET.fullmatch(url)
        if not (goes and shows):
            raise Reject(f"site: {name} links where it may not: {url[:80]}")


def own_addresses(values: str, fund: set[str]) -> dict[str, set[str]]:
    """Return the addresses that each page may show, by its name as a URL holds it."""
    rows = map(VALUE.fullmatch, values.splitlines())
    own = {
        f"proposals/{row['name']}.html": {row["address"]} - {"-"} for row in rows if row
    }
    own["index.php/projects"] = set().union(*own.values())
    own["donate/index.html"] = fund
    return own


def check_site(site: str, in_dir: str) -> None:
    """Refuse a site rendered from in_dir with a wrong address, markup or link."""
    hosts = read_names(str(Path(__file__).with_name("site-hosts")))
    listed = address_list.read(f"{in_dir}/addresses")
    codes = {row["address"]: row["code"] for row in listed}
    fund = {row["address"] for row in listed if row["fund"]}
    own = own_addresses(Path(in_dir, "values").read_text(), fund)
    spans = json.loads(Path(f"{Path(site)}.spans").read_text())
    for path in sorted(Path(site).rglob("*")):
        name = path.relative_to(site).as_posix()
        if path.is_dir() and not path.is_symlink():
            continue
        if name.startswith("qr/"):
            rows = qr.modules(codes.get(path.stem, ""))
            if rows is None or path.read_bytes() != qr.png(rows):
                raise Reject(f"site: {name} is not the QR code of a listed address")
            continue
        named = next(unlisted(name, set(), 0), None)
        if named:
            raise Reject(f"site: a name shows {named[0][:12]}...")
        if path.suffix in BINARY_SUFFIXES:
            continue
        # only a proposal's page holds a text of its own
        span = spans.get(name, []) if name.startswith("proposals/") else []
        check_page(path, name, own.get(quote(name), set()), hosts, range(*span or [0]))


def check_page(
    path: Path, name: str, own: set[str], hosts: set[str], body: range
) -> None:
    """Refuse a rendered page, feed or JSON file that shows what it may not."""
    page = path.read_bytes().decode(errors="replace")
    if path.suffix == ".html" and loose_ampersand(page):
        raise Reject(f"site: {name} holds an & that starts no character reference")
    # a feed reader decodes the XML, then shows the description as HTML
    decodes = 2 if path.suffix == ".xml" else 1
    if JSON_SERVED.fullmatch(name):
        texts = read_json(name, page)
        text = "".join(texts)
    else:
        texts, text = [page], page
        for _ in range(decodes):
            text = html.unescape(text)
    if text.translate(BIDI_CONTROLS) != text:
        raise Reject(f"site: {name} holds a bidi control, which reorders text")
    shown = next((f for t in texts for f in unlisted(t, own, decodes)), None)
    if shown:
        raise Reject(f"site: {name} shows {shown[0][:12]}..., not its own address")
    if path.suffix == ".html":
        check_markup(name, page, hosts, own, body)
