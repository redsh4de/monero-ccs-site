"""Stylesheets, which may show no text of their own."""

import re

from guards.common import Reject


# CSS shows text of its own only through strings, functions such as attr(),
# counters, list markers and url(), so each has an allowlist

# a browser reads whichever token starts first: a /* in a url() is part of the url.
# An unclosed string ends at its line's end, and the others at the file's end
TOKEN = re.compile(
    r"/\*.*?(?:\*/|\Z)|\"[^\"\n]*(?:\"|\n|\Z)|'[^'\n]*(?:'|\n|\Z)"
    r"|(?<![\w-])url\((?![ \n]*[\"'])[^)]*(?:\)|\Z)",
    re.S,
)
# an at-rule, or a function up to its bracket, as site-css lists them
NAME = re.compile(r"@[\w-]*|[\w-]+\(")
STYLE_VALUES = {"content": {'""'}, "list-style": {"none"}}


def check_style(what: str, css: str, files: set[str], allowed: set[str]) -> None:
    """Refuse a stylesheet that could show text of its own.

    allowed holds the names that site-css lists.
    """
    tokens = TOKEN.findall(css)
    odd = {t for t in tokens if t[0] in "\"'"} - {'""'}
    odd |= {t[4:].removesuffix(")") for t in tokens if t[0] == "u"} - files
    css = TOKEN.sub(lambda t: {"/": " ", "u": "url()"}.get(t[0][0], '""'), css)
    odd |= set(NAME.findall(css)) - allowed
    parts = re.split("([;{}])", css + ";")
    for text, end in zip(parts[::2], parts[1::2]):
        name, colon, value = text.partition(":")
        name, value = name.strip(), value.strip()
        if end == "{" or not colon or name.startswith("--"):
            continue
        if name not in allowed or value not in STYLE_VALUES.get(name, {value}):
            odd.add(f"{name}:{value}")
    if odd:
        raise Reject(f"{what} could show text of its own: {min(odd)[:40]}")
