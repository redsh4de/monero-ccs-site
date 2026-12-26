"""update.py: what the web server serves after each push, release and list."""

import json
import os
import re
import shutil
import stat
import xml.etree.ElementTree as ET

import pytest

from harness import replaced, run
from signing import ADDRESS_LIST, CODE, GENERAL_FUND
from web import A, B, C, COMMIT, DIST

UNLISTED = "4" + "U" * 94


def set_address(proposal, address):
    """Return an edit for WebServer.push that gives the proposal this address."""

    def edit(text):
        found = re.search(rf"^proposal {proposal} .*$", text, flags=re.M)
        line = found[0] if found else f"proposal {proposal} "
        return replaced(text, line, re.sub(r"address=\S*$", f"address={address}", line))

    return edit


def bad_first_line(text):
    return text.replace("\n", " <b>\n", 1)


def broken_release(tmp_path, template, old, new):
    dist = shutil.copytree(DIST, tmp_path / f"dist-{template}")
    page = dist / "templates" / template
    page.write_text(replaced(page.read_text(), old, new))
    return dist


def test_without_a_signed_list_every_donation_box_is_closed(web):
    ADDRESS_LIST.write_text(f"{A} {CODE}\ngeneral-fund {GENERAL_FUND} {CODE}\n")
    web.install(1)
    web.push()
    web.update()
    assert web.open_boxes() == 0
    assert "Nothing needs funding" not in web.page("index.html")
    assert "/qr/" not in web.page("donate/index.html")


def test_a_signed_list_opens_the_listed_boxes_and_the_general_fund_qr(rendered):
    assert rendered.open_boxes() >= 1
    assert "/qr/" in rendered.page("donate/index.html")


def test_no_site_shows_before_the_first_push(web):
    web.install(1)
    web.update()
    assert not web.current.exists()


def test_a_longer_list_opens_no_box_for_an_address_the_pins_refuse(web, sign_list):
    sign_list(A)
    web.install(1)
    web.push()
    web.update()
    funding = set_address("example-funding", B)
    second = set_address("example-no-address", B)
    web.push(edit=lambda text: second(funding(text)))
    web.update()
    assert web.applied() == web.pushed
    sign_list(A, B)
    web.update()
    assert web.open_boxes() == 0


def test_a_proposal_that_needs_no_funding_shows_no_donation_box(web, sign_list):
    sign_list(A, B, C)
    web.install(1)
    funded = set_address("example-funded", B)
    in_progress = set_address("example-progress", C)
    web.push(edit=lambda text: in_progress(funded(text)))
    web.update()
    assert web.applied() == web.pushed
    assert web.open_boxes() == 1


@pytest.mark.parametrize(
    "path",
    [
        "index.html",
        "funding-required/index.html",
        "proposals/example-funding.html",
        "status.json",
        "index.php/projects",
        "feed.xml",
    ],
)
def test_a_run_serves_every_page_kind(rendered, path):
    assert rendered.page(path)


def test_a_run_serves_the_qr_codes(rendered):
    assert list((rendered.current / "qr").glob("*.png"))


def test_the_feed_lists_the_funding_proposals_newest_first(rendered):
    items = ET.fromstring(rendered.page("feed.xml")).findall("channel/item")
    links = [item.findtext("link").rsplit("/", 1)[1] for item in items]
    assert links == [
        "example-funding.html",
        "example-funded.html",
        "example-no-address.html",
    ]


def test_the_feed_links_to_site(rendered):
    default = "<link>https://ccs.getmonero.org/proposals/example-funding.html</link>"
    assert default in rendered.page("feed.xml")
    rendered.update(SITE="https://staging.example")
    staging = "<link>https://staging.example/proposals/example-funding.html</link>"
    assert staging in rendered.page("feed.xml")


def test_status_json_names_only_the_release_commit_and_merge_requests(rendered):
    status = json.loads(rendered.page("status.json"))
    assert sorted(status) == ["commit", "merge_requests", "release"]
    assert status["commit"] == COMMIT


def test_no_templates_are_served(rendered):
    assert not (rendered.current / "templates").exists()


def test_the_tree_is_world_readable(rendered):
    mode = os.stat(rendered.current.resolve()).st_mode
    assert stat.S_IMODE(mode) == 0o755


def test_a_newer_push_with_the_same_values_makes_no_new_tree(rendered):
    tree, before = rendered.tree(), rendered.applied()
    rendered.push()
    rendered.update()
    assert rendered.tree() == tree
    assert rendered.applied() > before
    rendered.update()
    assert rendered.tree() == tree


def test_an_older_push_is_ignored(rendered):
    applied = rendered.applied()
    rendered.push(
        edit=lambda text: re.sub(r"updated \d+", f"updated {applied - 100}", text)
    )
    rendered.update()
    assert rendered.applied() == applied


def test_a_donation_renders_a_new_tree(rendered):
    tree = rendered.tree()
    rendered.push(raised="12")
    rendered.update()
    assert rendered.tree() != tree
    assert rendered.raised() == 12.0
    assert "Raised 12 of 25 XMR" in rendered.page("feed.xml")


def test_a_stylesheet_keeps_its_time_through_a_render(rendered):
    """nginx tells a browser by it that its copy is current."""
    path = next(rendered.current.glob("_astro/*.css")).relative_to(rendered.current)
    changed = (rendered.current / path).stat().st_mtime
    rendered.push(raised="12")
    rendered.update()
    assert (rendered.current / path).stat().st_mtime == changed


def test_an_address_the_new_list_drops_disappears_and_the_old_values_stay(
    rendered, sign_list
):
    sign_list(C)
    rendered.push(raised="99", edit=bad_first_line)
    rendered.update()
    assert A not in rendered.page("proposals/example-funding.html")
    assert A not in rendered.page("index.php/projects")
    assert rendered.raised() == 10.0


def test_a_push_giving_an_address_to_another_proposal_is_refused(rendered, sign_list):
    sign_list(A, B)
    rendered.update()
    applied = rendered.applied()
    rendered.push(raised="16", edit=set_address("example-no-address", A))
    refused = rendered.update()
    assert "example-no-address shows the address of example-funding" in refused.stderr
    assert rendered.applied() == applied
    assert A not in rendered.page("proposals/example-no-address.html")


def test_a_renamed_proposal_keeps_its_address_once_its_old_pin_is_deleted(
    rendered, sign_list
):
    sign_list(A, B)
    rendered.update()
    rendered.push(edit=lambda text: text.replace(" example-funding ", " renamed "))
    refused = rendered.update()
    assert "renamed shows the address of example-funding" in refused.stderr
    values = rendered.ccs / "state/values"
    run("sed", "-i", "/^pin example-funding /d", values)
    rendered.update()
    assert f"pin renamed {A}\n" in values.read_text()


def test_a_push_moving_a_proposal_to_another_listed_address_is_refused(
    rendered, sign_list
):
    sign_list(A, B)
    rendered.update()
    applied = rendered.applied()
    rendered.push(raised="16", edit=set_address("example-funding", B))
    refused = rendered.update()
    assert "example-funding moves off its address" in refused.stderr
    assert rendered.applied() == applied
    assert A in rendered.page("proposals/example-funding.html")


def test_a_new_list_without_the_pinned_address_releases_it(rendered, sign_list):
    sign_list(B)
    rendered.push(raised="16", edit=set_address("example-funding", B))
    rendered.update()
    assert B in rendered.page("proposals/example-funding.html")
    assert rendered.raised() == 16.0


def test_going_back_to_the_old_list_shows_the_old_address_again(rendered, sign_list):
    sign_list(B)
    rendered.push(edit=set_address("example-funding", B))
    rendered.update()
    sign_list(A)
    rendered.push(raised="13")
    rendered.update()
    assert A in rendered.page("proposals/example-funding.html")
    assert rendered.raised() == 13.0


def test_a_new_release_renders_and_status_names_it(rendered):
    tree = rendered.tree()
    rendered.install(2)
    rendered.update()
    assert rendered.served("release") == 2
    assert rendered.tree() != tree


def test_a_release_whose_template_shows_an_unlisted_address_is_refused(
    rendered, tmp_path
):
    tree = rendered.tree()
    dist = broken_release(tmp_path, "home.html", "</body>", f"<p>{UNLISTED}</p></body>")
    rendered.install(3, dist)
    rendered.push(raised="14")
    rendered.update(refusal="which isn't on the signed list")
    assert rendered.tree() == tree
    served = rendered.current.rglob("*")
    assert not any(
        UNLISTED in f.read_text(errors="replace") for f in served if f.is_file()
    )


@pytest.mark.parametrize("template", ["home.html", "proposal.html"])
def test_a_release_that_hides_a_link_to_an_unlisted_host_is_refused(
    rendered, tmp_path, template
):
    tree = rendered.tree()
    hidden = '<a href="https:/[[ "/" ]]evil.example/">x</a></body>'
    rendered.install(3, broken_release(tmp_path, template, "</body>", hidden))
    rendered.update(refusal="links where it may not: https://evil.example/")
    assert rendered.tree() == tree


def test_a_release_whose_status_json_shows_an_unlisted_address_is_refused(rendered):
    tree = rendered.tree()
    rendered.install(3)
    script = rendered.lib / "releases/3/deploy/web/update.py"
    script.write_text(
        replaced(script.read_text(), '"commit": commit', f'"commit": "{UNLISTED}"')
    )
    rendered.update(refusal="the render shows an address or a link it may not")
    assert rendered.tree() == tree


def test_a_pin_is_kept_when_the_run_that_shows_its_address_fails_after_the_switch(
    rendered, sign_list
):
    proposals = rendered.ccs / "fetch/trees" / COMMIT / "proposals"
    shutil.copy(proposals / "example-no-address.md", proposals / "example-two.md")
    sign_list(A, B)
    rendered.push(raised="11", edit=set_address("example-no-address", B))
    marker = rendered.ccs / "state/rendered"
    marker.unlink()
    marker.mkdir()
    rendered.update(refusal="Is a directory")
    marker.rmdir()
    assert B in rendered.page("proposals/example-no-address.html")

    def move(text):
        line = f"proposal example-two raised=0 contributions=0 address={B}\n"
        text = set_address("example-no-address", "-")(text)
        return replaced(text, "gitlab ", line + "gitlab ")

    rendered.push(raised="12", edit=move)
    refused = rendered.update()
    assert "example-two shows the address of example-no-address" in refused.stderr


def test_a_release_whose_render_fails_keeps_the_site_and_leaves_the_values_unapplied(
    rendered, tmp_path
):
    tree, applied = rendered.tree(), rendered.applied()
    dist = broken_release(tmp_path, "proposal.html", "[[ it.title ]]", "[[ it.nope ]]")
    rendered.install(4, dist)
    rendered.push(raised="15")
    rendered.update(refusal="has no attribute 'nope'")
    assert rendered.applied() == applied
    assert rendered.tree() == tree
    assert rendered.served("release") == 1
    rendered.install(5)
    rendered.update()
    assert rendered.raised() == 15.0
    assert rendered.applied() > applied


def test_two_trees_are_kept_through_a_linked_ccs_dir(rendered, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(rendered.ccs)
    for raised in ("12", "13"):
        rendered.push(raised=raised)
        rendered.update(CCS_DIR=str(link))
        assert rendered.trees() == 2
