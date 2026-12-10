"""What the build and site checks share: the file types, hosts and references."""

import re
from html.entities import html5

from guards.common import LIST_CAP, lines, read_capped

BINARY_SUFFIXES = {".woff2", ".avif", ".png"}
# browsers and html.unescape agree only on a reference that ends in ; and names a
# character. A browser leaves &gt6 in an attribute as is, and a template could
# finish &[##]#x202E; as it renders
REFERENCE = re.compile(r"&(?:#[0-9]+;|#[xX][0-9a-fA-F]+;|([A-Za-z][A-Za-z0-9]*;))?")


def read_hosts(path: str) -> set[str]:
    """Return the hosts the site may name, one a line; # starts a comment."""
    rows = lines(read_capped(path, LIST_CAP, "hosts"), "hosts")
    return {row.split("#", 1)[0].strip().lower() for row in rows} - {""}


def loose_ampersand(text: str) -> bool:
    """Return True if an & starts no reference that ends in ; and names a character."""
    return any(
        ref[0] == "&" or ref[1] and ref[1] not in html5
        for ref in REFERENCE.finditer(text)
    )
