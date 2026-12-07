"""A release's tag is site-vN, where N is its version."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from guards.release import tag_for, version_of


def test_version_of_reads_the_version():
    assert version_of("site-v12") == 12


@given(st.integers(min_value=1))
def test_version_of_reads_back_every_versions_tag(version):
    assert version_of(tag_for(version)) == version


@pytest.mark.parametrize("tag", ["v12", "site-v", "site-v0", "site-v1x", "site-v-1"])
def test_version_of_refuses_a_malformed_tag(tag):
    assert version_of(tag) is None
