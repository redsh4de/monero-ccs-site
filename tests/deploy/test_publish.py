"""publish.py: what the web server serves after each push, release and list."""

import json
import os
import re
import shutil
import stat
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from harness import replaced, run, stand_in
from signing import ADDRESS_KEYRING, ADDRESS_LIST, CODE, GENERAL_FUND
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
    web.publish()
    assert web.open_boxes() == 0
    assert "Nothing needs funding" not in web.page("index.html")
    assert "/qr/" not in web.page("donate/index.html")
    assert "Example without an address" in web.page("funding-required/index.html")
    for path in ("donate/index.html", "proposals/example-no-address.html"):
        assert "The donation address isn't available right now." in web.page(path)


def test_a_signed_list_opens_the_listed_boxes_and_the_general_fund_qr(rendered):
    assert rendered.open_boxes() >= 1
    boxes = {"proposals/example-funding.html": A, "donate/index.html": GENERAL_FUND}
    for path, address in boxes.items():
        page = rendered.page(path)
        assert f'src="/qr/{address}.png"' in page
        assert f">{address}</code>" in page
        assert f'href="monero:{address}"' in page


def test_a_push_without_addresses_closes_every_donation_box(rendered):
    rendered.push(edit=set_address("example-funding", "-"))
    rendered.publish()
    assert rendered.open_boxes() == 0


def test_a_list_of_5000_addresses_opens_its_boxes(web, sign_list):
    sign_list(*[C] * 4999, A)
    web.install(1)
    web.push()
    web.publish()
    assert web.open_boxes() == 1


def test_no_site_shows_before_the_first_push(web):
    web.install(1)
    web.publish()
    assert not web.current.exists()


def test_a_longer_list_opens_no_box_for_an_address_the_pins_refuse(web, sign_list):
    sign_list(A)
    web.install(1)
    web.push()
    web.publish()
    funding = set_address("example-funding", B)
    second = set_address("example-no-address", B)
    web.push(edit=lambda text: second(funding(text)))
    web.publish()
    assert web.applied() == web.pushed
    sign_list(A, B)
    web.publish()
    assert web.open_boxes() == 0


def test_a_proposal_that_needs_no_funding_shows_no_donation_box(web, sign_list):
    sign_list(A, B, C)
    web.install(1)
    funded = set_address("example-funded", B)
    in_progress = set_address("example-progress", C)
    web.push(edit=lambda text: in_progress(funded(text)))
    web.publish()
    assert web.applied() == web.pushed
    assert web.open_boxes() == 1
    page = web.page("proposals/example-funded.html")
    assert "Fully funded" in page and B not in page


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
    rendered.publish(SITE="https://staging.example")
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
    rendered.publish()
    assert rendered.tree() == tree
    assert rendered.applied() > before
    rendered.publish()
    assert rendered.tree() == tree


def test_an_older_push_is_ignored(rendered):
    applied = rendered.applied()
    rendered.push(
        edit=lambda text: re.sub(r"updated \d+", f"updated {applied - 100}", text)
    )
    rendered.publish()
    assert rendered.applied() == applied


def test_a_donation_renders_a_new_tree(rendered):
    tree = rendered.tree()
    counted = ("contributions=3 ", "contributions=4 ")
    rendered.push(raised="12", edit=lambda text: replaced(text, *counted))
    rendered.publish()
    assert rendered.tree() != tree
    page = rendered.page("proposals/example-funding.html")
    assert "Raised 12 of 25 XMR" in page and "4 contributions" in page
    assert rendered.raised() == 12.0
    assert "Raised 12 of 25 XMR" in rendered.page("feed.xml")


def test_a_merge_and_an_idea_show_with_no_new_amount(rendered):
    tree = rendered.ccs / "fetch/trees" / COMMIT
    merged = shutil.copytree(tree, tree.with_name("8" * 40))
    proposals = merged / "proposals"
    shutil.copy(proposals / "example-no-address.md", proposals / "example-new.md")
    for name, old, new in [
        ("example-new", "Example without an address", "A new proposal"),
        ("example-funding", "Example funding & fees", "A new title"),
        ("example-funding", "still needs funding.", "has a new text."),
        ("example-progress", "status: unfinished", "status: finished"),
    ]:
        proposal = proposals / f"{name}.md"
        proposal.write_text(replaced(proposal.read_text(), old, new))
    (rendered.ccs / "in/repo").unlink()
    (rendered.ccs / "in/repo").symlink_to(merged)
    rendered.publish()
    cards = rendered.page("funding-required/index.html")
    assert "A new proposal" in cards and "A new title" in cards
    assert "has a new text." in rendered.page("proposals/example-funding.html")
    assert "Unfinished" not in rendered.page("proposals/example-progress.html")

    ideas = rendered.ccs / "in/open.json"
    ideas.write_text(replaced(ideas.read_text(), "Example idea", "A new idea"))
    rendered.publish()
    assert "A new idea" in rendered.page("ideas/index.html")


def test_a_push_during_a_render_shows_too(rendered, tmp_path):
    values, late = rendered.ccs / "in/values", tmp_path / "late"
    rendered.push(raised="13")
    first = values.read_text()
    rendered.push(raised="14")
    values.rename(late)
    values.write_text(first)
    script = f"#!/bin/sh\n[ ! -e {late} ] || mv {late} {values}\n"
    path = stand_in(
        tmp_path / "bin", "timeout", script + 'exec /usr/bin/timeout "$@"\n'
    )
    rendered.publish(PATH=path)
    assert rendered.raised() == 14.0


def test_a_power_cut_before_the_switch_leaves_the_last_site_whole(rendered, tmp_path):
    """The power goes as the new site is written to disk."""
    tree = rendered.tree()
    rendered.push(raised="12")
    path = stand_in(tmp_path / "bin", "sync", '#!/bin/sh\nkill -KILL "$PPID"\n')
    rendered.publish(PATH=path, refusal="")
    assert rendered.tree() == tree
    assert rendered.raised() == 10.0
    rendered.publish()
    assert rendered.raised() == 12.0


def test_a_stylesheet_keeps_its_time_through_a_render(rendered):
    """nginx tells a browser by it that its copy is current."""
    path = next(rendered.current.glob("_astro/*.css")).relative_to(rendered.current)
    changed = (rendered.current / path).stat().st_mtime
    page = "proposals/example-funding.html"
    written = (rendered.current / page).stat().st_mtime
    rendered.push(raised="12")
    rendered.publish()
    assert (rendered.current / path).stat().st_mtime == changed
    assert (rendered.current / page).stat().st_mtime > written


def test_an_address_the_new_list_drops_disappears_and_the_old_values_stay(
    rendered, sign_list
):
    sign_list(C)
    rendered.push(raised="99", edit=bad_first_line)
    rendered.publish()
    assert A not in rendered.page("proposals/example-funding.html")
    assert A not in rendered.page("index.php/projects")
    assert rendered.raised() == 10.0


def test_an_address_given_to_another_proposal_shows_only_for_its_own(
    rendered, sign_list
):
    sign_list(A, B)
    rendered.publish()
    rendered.push(raised="16", edit=set_address("example-no-address", A))
    rendered.publish()
    assert rendered.raised() == 16.0
    assert A in rendered.page("proposals/example-funding.html")
    assert A not in rendered.page("proposals/example-no-address.html")


def test_a_renamed_proposal_keeps_its_address_once_its_old_pin_is_deleted(
    rendered, sign_list
):
    sign_list(A, B)
    rendered.publish()
    rendered.push(edit=lambda text: text.replace(" example-funding ", " renamed "))
    rendered.publish()
    values = rendered.ccs / "state/values"
    assert f"pin renamed {A}\n" not in values.read_text()
    run("sed", "-i", "/^pin example-funding /d", values)
    rendered.push(edit=lambda text: text.replace(" example-funding ", " renamed "))
    rendered.publish()
    assert f"pin renamed {A}\n" in values.read_text()


def test_a_proposal_moved_to_another_listed_address_closes_only_its_box(
    rendered, sign_list
):
    sign_list(A, B, C)
    second = set_address("example-no-address", C)
    rendered.push(edit=second)
    rendered.publish()
    assert rendered.open_boxes() == 2
    moved = set_address("example-funding", B)
    rendered.push(raised="16", edit=lambda text: moved(second(text)))
    rendered.publish()
    assert rendered.raised() == 16.0
    page = rendered.page("proposals/example-funding.html")
    assert A not in page and B not in page
    assert C in rendered.page("proposals/example-no-address.html")
    run("sed", "-i", "/^pin example-funding /d", rendered.ccs / "state/values")
    rendered.push(raised="16", edit=lambda text: moved(second(text)))
    rendered.publish()
    assert B in rendered.page("proposals/example-funding.html")
    assert C in rendered.page("proposals/example-no-address.html")
    pins = (rendered.ccs / "state/values").read_text()
    assert f"pin example-funding {B}\n" in pins and f" {A}\n" not in pins


def test_a_new_list_without_the_pinned_address_releases_it(rendered, sign_list):
    sign_list(B)
    rendered.push(raised="16", edit=set_address("example-funding", B))
    rendered.publish()
    assert B in rendered.page("proposals/example-funding.html")
    assert (rendered.current / f"qr/{B}.png").exists()
    assert rendered.raised() == 16.0


def test_going_back_to_the_old_list_shows_the_old_address_again(rendered, sign_list):
    sign_list(B)
    rendered.push(edit=set_address("example-funding", B))
    rendered.publish()
    sign_list(A)
    rendered.push(raised="13")
    rendered.publish()
    assert A in rendered.page("proposals/example-funding.html")
    assert rendered.raised() == 13.0


def test_an_extended_signer_key_opens_the_boxes_its_expiry_closed(rendered, keys):
    past = ["--faked-system-time", "20250101T000000"]
    keys.gpg(*past, "--quick-gen-key", "lapsed", "ed25519", "sign", "1d")
    sign = ["--local-user", "lapsed", "--detach-sign", "--armor", "-o-", ADDRESS_LIST]
    Path(f"{ADDRESS_LIST}.asc").write_bytes(keys.gpg(*past, *sign))
    boxes = rendered.open_boxes()
    keys.keyring(ADDRESS_KEYRING, "lapsed")
    rendered.push()
    rendered.publish()
    assert rendered.open_boxes() == 0
    keys.gpg("--quick-set-expire", keys.fingerprint("lapsed"), "0")
    keys.keyring(ADDRESS_KEYRING, "lapsed")
    rendered.push()
    rendered.publish()
    assert rendered.open_boxes() == boxes
    assert A in rendered.page("proposals/example-funding.html")


def test_a_new_release_renders_and_status_names_it(rendered):
    tree = rendered.tree()
    rendered.install(2)
    rendered.publish()
    assert rendered.served("release") == 2
    assert rendered.tree() != tree
    rendered.install(3)
    funding = set_address("example-funding", "-")
    second = set_address("example-no-address", A)
    rendered.push(edit=lambda text: second(funding(text)))
    rendered.publish()
    assert A not in rendered.page("proposals/example-no-address.html")


def test_a_release_whose_template_shows_an_unlisted_address_is_refused(
    rendered, tmp_path
):
    tree = rendered.tree()
    dist = broken_release(tmp_path, "home.html", "</body>", f"<p>{UNLISTED}</p></body>")
    rendered.install(3, dist)
    rendered.push(raised="14")
    rendered.publish(refusal="not its own address")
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
    rendered.publish(refusal="links where it may not: https://evil.example/")
    assert rendered.tree() == tree


def test_a_release_whose_status_json_shows_an_unlisted_address_is_refused(rendered):
    tree = rendered.tree()
    rendered.install(3)
    script = rendered.lib / "releases/3/deploy/web/publish.py"
    split = f"{UNLISTED[:47]}\N{ZERO WIDTH SPACE}{UNLISTED[47:]}"
    script.write_text(
        replaced(script.read_text(), '"commit": commit', f'"commit": ["{split}"]')
    )
    rendered.publish(refusal="the render shows an address or a link it may not")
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
    rendered.publish(refusal="Is a directory")
    marker.rmdir()
    assert B in rendered.page("proposals/example-no-address.html")

    def move(text):
        line = f"proposal example-two raised=0 contributions=0 address={B}\n"
        text = set_address("example-no-address", "-")(text)
        return replaced(text, "gitlab ", line + "gitlab ")

    rendered.push(raised="12", edit=move)
    rendered.publish()
    assert B not in rendered.page("proposals/example-two.html")


def test_a_pin_is_on_disk_before_the_site_shows_its_address(
    rendered, sign_list, tmp_path
):
    """So a power cut takes no pin with it. The run stops where it syncs the pins."""
    state = rendered.ccs / "state"
    script = f'#!/bin/sh\n[ "$2" != {state} ] && exec /usr/bin/sync "$@"\nexit 1\n'
    sign_list(A, B)
    rendered.push(edit=set_address("example-no-address", B))
    path = stand_in(tmp_path / "bin", "sync", script)
    rendered.publish(refusal="'sync', '-f'", PATH=path)
    assert f"pin example-no-address {B}\n" in (state / "values").read_text()
    assert B not in rendered.page("proposals/example-no-address.html")


def test_a_release_whose_render_fails_keeps_the_site_and_leaves_the_values_unapplied(
    rendered, tmp_path
):
    tree, applied = rendered.tree(), rendered.applied()
    dist = broken_release(tmp_path, "proposal.html", "[[ it.title ]]", "[[ it.nope ]]")
    rendered.install(4, dist)
    rendered.push(raised="15")
    rendered.publish(refusal="has no attribute 'nope'")
    assert rendered.applied() == applied
    assert rendered.tree() == tree
    assert rendered.served("release") == 1
    rendered.install(5)
    rendered.publish()
    assert rendered.raised() == 15.0
    assert rendered.applied() > applied


def test_a_render_that_takes_too_long_keeps_the_site(rendered, tmp_path):
    """A stand-in cuts its limit of 300 s to 0.1 s."""
    tree = rendered.tree()
    script = '#!/bin/sh\nshift\nexec /usr/bin/timeout 0.1 "$@"\n'
    path = stand_in(tmp_path / "bin", "timeout", script)
    rendered.push(raised="15")
    rendered.publish(refusal="took more than 300 s", PATH=path)
    assert rendered.tree() == tree


def test_a_link_among_the_proposals_shows_no_file_of_the_server(rendered):
    """The fetch refuses one, but a taken-over fetch could plant it."""
    proposals = rendered.ccs / "fetch/trees" / COMMIT / "proposals"
    (proposals / "linked.md").symlink_to("/etc/passwd")
    rendered.push(raised="12")
    rendered.publish()
    assert rendered.raised() == 12.0
    assert not (rendered.current / "proposals/linked.html").exists()


def test_two_trees_are_kept_through_a_linked_ccs_dir(rendered, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(rendered.ccs)
    for raised in ("12", "13"):
        rendered.push(raised=raised)
        rendered.publish(CCS_DIR=str(link))
        assert rendered.trees() == 2
