"""A release's tag is site-vN, where N is its version."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from guards.release import release_tag, tag_for


def test_release_tag_reads_the_version():
    assert release_tag("site-v12") == 12


@given(st.integers(min_value=1))
def test_release_tag_reads_back_every_versions_tag(version):
    assert release_tag(tag_for(version)) == version


@pytest.mark.parametrize("tag", ["v12", "site-v", "site-v0", "site-v1x", "site-v-1"])
def test_release_tag_refuses_a_malformed_tag(tag):
    assert release_tag(tag) is None
