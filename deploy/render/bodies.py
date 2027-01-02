"""Proposal Markdown to HTML, through an allowlist."""

import html
import os
import re
import resource
import signal
import traceback
from typing import NoReturn

from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.anchors import anchors_plugin
from mdit_py_plugins.footnote import footnote_plugin

from checks.addresses import REMOVED, unlisted
from checks.markup import shows_image
from render.inputs import REPO

TAGS = "details|summary|sup"
ESCAPED_TAG = re.compile(rf"&lt;(/?({TAGS}))&gt;")
ALLOWED_TAG = re.compile(rf"</?({TAGS})>")
ALLOWED_SCHEMES = ("http", "https", "mailto")
SCHEME = re.compile(r"([a-z][a-z0-9+.-]*):", re.I)
COMMENT = re.compile(r"<!--.*?-->", re.S)
LIST_TAG = re.compile(r'<(/?)(ol|ul|li)\b(?: start="(\d+)")?[^<>]*>')

# characters, about three times the longest proposal's
BODY_CAP = 100_000
# characters of HTML, as a table or footnotes grow from little text
PAGE_CAP = 3 * BODY_CAP
# what a body's render may add in bytes and CPU seconds: markdown-it has no
# bound of its own, and pads each table row to the header's width
BODY_MEMORY = 300_000_000
BODY_SECONDS = 10
TOO_LONG = "<p>This proposal's text is too long to show here.</p>\n"
# how a child ends when its body fails: this status for memory, PAGE_CAP or an
# error, SIGKILL for CPU
OVER = 3


class Markdown(MarkdownIt):
    def validateLink(self, url: str) -> bool:
        """Return True if links may go to this URL; a link that fails stays text."""
        # browsers ignore whitespace and control characters in a scheme
        probe = "".join(ch for ch in url if ch.isprintable() and not ch.isspace())
        scheme = SCHEME.match(probe)
        return scheme is None or scheme.group(1).lower() in ALLOWED_SCHEMES

    def normalizeLink(self, url: str) -> str:
        """Return the URL as the link holds it, with what its author left out."""
        if url.startswith("#"):
            # as anchors_plugin writes a heading's id
            url = url.lower()
        elif url.startswith("www."):
            url = f"https://{url}"
        elif url.startswith("/uploads/"):
            # as GitLab writes an image dropped into a merge request
            url = f"{REPO}{url}"
        return super().normalizeLink(url)


def allow_tags(raw: str) -> str:
    """Drop comments, escape every tag, then turn back exactly the allowed ones."""
    return ESCAPED_TAG.sub(r"<\1>", html.escape(COMMENT.sub("", raw), quote=True))


def image_as_link(image: Token, inside_link: bool) -> list[Token]:
    """Keep an image that may show; turn any other into a link, or text in one."""
    parts = image.children or []
    alt = "".join("\n" if p.type.endswith("break") else p.content for p in parts)
    src = image.attrs["src"]
    if shows_image(str(src)):
        # markdown-it would drop the alt text's escapes and entities
        image.children = [Token("text", "", 0, content=alt)]
        image.attrs["loading"] = "lazy"
        return [image]
    text = Token("text", "", 0, content=f"Image: {alt or src}")
    if inside_link:
        return [text]
    return [
        Token("link_open", "a", 1, attrs={"href": src}),
        text,
        Token("link_close", "a", -1),
    ]


def narrow_inline(token: Token) -> None:
    children, links = [], 0
    for child in token.children or []:
        # a title shows on hover, and no address check reads it
        child.attrs.pop("title", None)
        if child.type == "image":
            children += image_as_link(child, inside_link=links > 0)
            continue
        if child.type == "link_open":
            links += 1
        elif child.type == "link_close":
            links -= 1
        elif child.type == "html_inline" and not ALLOWED_TAG.fullmatch(child.content):
            # shown as text, so the check below reads it
            child = Token("text", "", 0, content=COMMENT.sub("", child.content))
        children.append(child)
    # Check the text as shown: markup and the allowed tags add no characters.
    shown = "".join(c.content for c in children if c.type != "html_inline")
    urls = {"link_open": "href", "image": "src"}
    hrefs = " ".join(str(c.attrs[urls[c.type]]) for c in children if c.type in urls)
    if any(unlisted(shown, set(), 0)) or any(unlisted(hrefs, set(), 0)):
        children = [Token("text", "", 0, content=REMOVED)]
    token.children = children


def narrow(tokens: list[Token]) -> None:
    for token in tokens:
        if token.type == "inline":
            narrow_inline(token)
        elif token.type == "html_block":
            token.content = allow_tags(token.content)
            if any(unlisted(token.content, set())):
                token.content = REMOVED
        elif token.type in ("fence", "code_block") and any(
            unlisted(token.content, set(), 0)
        ):
            token.content = REMOVED
        elif token.type in ("th_open", "td_open") and "style" in token.attrs:
            # a class, as the CSP blocks inline styles
            align = str(token.attrs.pop("style")).removeprefix("text-align:")
            token.attrs["class"] = f"align-{align}"


MARKDOWN = Markdown("gfm-like", {"html": True}).use(footnote_plugin)
MARKDOWN.core.ruler.push("narrow", lambda state: narrow(state.tokens))
# an id on each heading, for links to it; after narrow(), so no id holds an address
MARKDOWN.use(anchors_plugin, max_level=6)


def numbered(page: str) -> str:
    """Return the page with each list item's number in place of its tag.

    A browser shows the number, which could be part of an address.
    """
    # the next number of each open list, and None for one with bullets
    lists: list[int | None] = []

    def shown(tag: re.Match[str]) -> str:
        closes, name, start = tag.groups()
        if name != "li" and closes:
            lists.pop()
        elif name != "li":
            lists.append(int(start or 1) if name == "ol" else None)
        elif not closes and (number := lists[-1]) is not None:
            lists[-1] = number + 1
            return str(number)
        return tag[0]

    return LIST_TAG.sub(shown, page)


def to_html(markdown: str) -> str:
    page = MARKDOWN.render(markdown)
    # narrow() checks each block alone, and checks/site.py also finds an address
    # split across blocks, or in an attribute such as a code block's language
    if any(unlisted(numbered(page), set())):
        return f"<p>{REMOVED}</p>\n"
    return page


def render_in_child(markdown: str, pipe: int) -> NoReturn:
    """Limit this process, write the body's HTML to the pipe, and exit."""
    status = 1
    try:
        with open("/proc/self/statm", encoding="ascii") as file:
            held = int(file.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
        resource.setrlimit(resource.RLIMIT_AS, (held + BODY_MEMORY,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (BODY_SECONDS,) * 2)
        # from here a failure is the body's, a parser bug it trips included
        status = OVER
        page = to_html(markdown)
        if len(page) <= PAGE_CAP:
            with open(pipe, "wb") as out:
                out.write(page.encode())
            status = 0
    except MemoryError:
        pass
    except BaseException:
        traceback.print_exc()
    finally:
        os._exit(status)


def render(markdown: str) -> str:
    """Return the body as HTML, made in a child held to its own limits, or TOO_LONG.

    A child that cannot set its limits raises, rather than show every body as too long.
    """
    if len(markdown) > BODY_CAP:
        return TOO_LONG
    read, write = os.pipe()
    child = os.fork()
    if child == 0:
        render_in_child(markdown, write)
    os.close(write)
    with open(read, "rb") as pipe:
        data = pipe.read()
    status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    if status == 0:
        return data.decode()
    if status in (OVER, -signal.SIGKILL):
        return TOO_LONG
    raise RuntimeError(f"a body's render ended with status {status}")


# rendered once in the parent, so each child inherits what the first parse builds
to_html("www.example.com 4" + "K" * 94)
