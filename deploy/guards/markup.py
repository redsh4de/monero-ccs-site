"""What the build and site checks share: the file types, hosts and references."""

import re
import urllib.parse
from html.entities import html5

from guards.common import LIST_CAP, lines, read_capped

BINARY_SUFFIXES = {".woff2", ".avif", ".png"}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
# browsers and html.unescape agree only on a reference that ends in ; and names a
# character. A browser leaves &gt6 in an attribute as is, and a template could
# finish &[##]#x202E; as it renders
REFERENCE = re.compile(r"&(?:#[0-9]+;|#[xX][0-9a-fA-F]+;|([A-Za-z][A-Za-z0-9]*;))?")


def read_hosts(path: str) -> set[str]:
    """Return the hosts the site may name, one a line; # starts a comment."""
    rows = lines(read_capped(path, LIST_CAP, "hosts"), "hosts")
    return {row.split("#", 1)[0].strip().lower() for row in rows} - {""}


def shows_image(url: str, hosts: set[str]) -> bool:
    """Return True if a proposal may show the image at url, from a listed host."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme.lower() == "https"
        and parts.username is None
        and port is None
        and not parts.query
        and not parts.fragment
        and parts.hostname in hosts
        and parts.path.lower().endswith(IMAGE_SUFFIXES)
        # GitHub's and GitLab's page about a file, not the file
        and "/blob/" not in parts.path
    )


def loose_ampersand(text: str) -> bool:
    """Return True if an & starts no reference that ends in ; and names a character."""
    return any(
        ref[0] == "&" or ref[1] and ref[1] not in html5
        for ref in REFERENCE.finditer(text)
    )
