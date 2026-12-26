"""A build carries no font or image that is not byte for byte a file of the tag."""

import pytest

from guards.build import check_build
from guards.common import Reject

LOGO = b"\x89PNG the logo as committed"


@pytest.fixture
def tag(tmp_path):
    folder = tmp_path / "tag"
    (folder / "src/assets").mkdir(parents=True)
    (folder / "src/assets/logo.png").write_bytes(LOGO)
    return folder


def build(tmp_path, logo):
    """Return a built site holding one page and the logo, with nothing listed."""
    dist = tmp_path / "dist"
    (dist / "_astro").mkdir(parents=True)
    (dist / "index.html").write_text("<p>the site</p>")
    (dist / "_astro/logo.Bx1Kq3.png").write_bytes(logo)
    (tmp_path / "site-hosts").touch()
    (tmp_path / "site-css").touch()
    return dist


def test_build_of_the_tags_own_images_passes(tmp_path, tag):
    dist = build(tmp_path, LOGO)
    check_build(dist, tmp_path, tag)


def test_planted_image_is_refused(tmp_path, tag):
    dist = build(tmp_path, b"\x89PNG an image of another address")
    with pytest.raises(Reject, match="logo.Bx1Kq3.png isn't byte for byte"):
        check_build(dist, tmp_path, tag)
