"""What a page may hold: file types, hosts, images and character references."""

import re
from html.entities import html5

from checks.common import LIST_CAP, lines, read_capped

BINARY_SUFFIXES = {".woff2", ".avif", ".png"}
# browsers and html.unescape agree only on a reference that ends in ; and names a
# character. A browser leaves &gt6 in an attribute as is, and a template could
# finish &[##]#x202E; as it renders
REFERENCE = re.compile(r"&(?:#[0-9]+;|#[xX][0-9a-fA-F]+;|([A-Za-z][A-Za-z0-9]*;))?")
# Images that no author can change after review: a file at one commit on GitLab, or an
# upload to GitLab or GitHub. No segment starts with a dot, so none leaves the commit. A
# project is two names, so no branch passes for a commit.
SEGMENT = r"/[\w-][\w.-]*"
PROJECT = r"(/\w[\w.-]*){2}"
IMAGE_PATHS = {
    "repo.getmonero.org": rf"{PROJECT}/-/raw/[0-9a-f]{{40}}({SEGMENT})+"
    rf"|({PROJECT}|/-/project/\d+)/uploads/[0-9a-f]{{32}}{SEGMENT}",
    "user-images.githubusercontent.com": rf"({SEGMENT})+",
}


def read_names(path: str) -> set[str]:
    """Return the names that site-hosts or site-css lists; # starts a comment."""
    rows = lines(read_capped(path, LIST_CAP, path), path)
    return {row.split("#", 1)[0].strip() for row in rows} - {""}


def loose_ampersand(text: str) -> bool:
    """Return True if an & starts no reference that ends in ; and names a character."""
    return any(
        ref[0] == "&" or ref[1] and ref[1] not in html5
        for ref in REFERENCE.finditer(text)
    )


def shows_image(url: str) -> bool:
    """Return True if a page may show the image at url."""
    image = r"\.(?i:png|jpe?g|gif|webp)"
    return any(
        re.fullmatch(rf"https://(?i:{re.escape(host)})({path}){image}", url, re.A)
        for host, path in IMAGE_PATHS.items()
    )
