"""Proposal Markdown to HTML, through an allowlist."""

import html
import os
import re
import resource
import signal
import traceback
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.footnote import footnote_plugin

from guards.markup import read_hosts, shows_image
from safety import REMOVED, unlisted

TAGS = "details|summary|sup"
ESCAPED_TAG = re.compile(rf"&lt;(/?({TAGS}))&gt;")
ALLOWED_TAG = re.compile(rf"</?({TAGS})>")
ALLOWED_SCHEMES = ("http", "https", "mailto")
SCHEME = re.compile(r"([a-z][a-z0-9+.-]*):", re.I)
COMMENT = re.compile(r"<!--.*?-->", re.S)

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


MARKDOWN = Markdown("gfm-like", {"html": True}).use(footnote_plugin)
HOSTS = read_hosts(str(Path(__file__).resolve().parents[1] / "site-hosts"))


def allow_tags(raw: str) -> str:
    """Drop comments, escape every tag, then turn back exactly the allowed ones."""
    return ESCAPED_TAG.sub(r"<\1>", html.escape(COMMENT.sub("", raw), quote=True))


def alt_text(image: Token) -> str:
    # its text as parsed: its source still holds escapes, entities and markup
    parts = image.children or []
    return "".join("\n" if p.type.endswith("break") else p.content for p in parts)


def image_as_link(image: Token, inside_link: bool) -> list[Token]:
    """Keep an image from a listed host; turn any other into a link, or text in one."""
    src = image.attrs["src"]
    if shows_image(str(src), HOSTS):
        # a title shows on hover, and no address check reads it
        image.attrs.pop("title", None)
        image.attrs["loading"] = "lazy"
        return [image]
    text = Token("text", "", 0, content=f"Image: {alt_text(image) or src}")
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
        if child.type == "image":
            # one from an unlisted host would leak each visitor's IP to it
            children += image_as_link(child, inside_link=links > 0)
            continue
        if child.type == "link_open":
            links += 1
            # a title shows on hover, and no address check reads it
            child.attrs.pop("title", None)
        elif child.type == "link_close":
            links -= 1
        elif child.type == "html_inline" and not ALLOWED_TAG.fullmatch(child.content):
            # shown as text, so the check below reads it
            child = Token("text", "", 0, content=COMMENT.sub("", child.content))
        children.append(child)
    # Check the text as shown: markup and the allowed tags add no characters.
    shown = "".join(
        alt_text(c) if c.type == "image" else c.content
        for c in children
        if c.type != "html_inline"
    )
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
        elif token.type == "ordered_list_open":
            # its marker would show the number, which could end an address
            token.attrs.pop("start", None)
        elif token.type in ("th_open", "td_open") and "style" in token.attrs:
            # a class, as the CSP blocks inline styles
            align = str(token.attrs.pop("style")).removeprefix("text-align:")
            token.attrs["class"] = f"align-{align}"


def to_html(markdown: str) -> str:
    tokens = MARKDOWN.parse(markdown)
    narrow(tokens)
    page = MARKDOWN.renderer.render(tokens, MARKDOWN.options, {})
    # narrow() checks each block alone, and guards/site.py also finds an address
    # split across blocks, or in an attribute such as a code block's language
    if any(unlisted(page, set())):
        return f"<p>{REMOVED}</p>\n"
    return page


def render(markdown: str) -> str:
    """Return the body as HTML, made in a child held to its own limits, or TOO_LONG.

    A child that cannot set its limits raises, rather than show every body as too long.
    """
    if len(markdown) > BODY_CAP:
        return TOO_LONG
    read, write = os.pipe()
    child = os.fork()
    if child == 0:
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
                with open(write, "wb") as pipe:
                    pipe.write(page.encode())
                status = 0
        except MemoryError:
            pass
        except BaseException:
            traceback.print_exc()
        finally:
            os._exit(status)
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
to_html("www.example.com 4" + "1" * 94)
