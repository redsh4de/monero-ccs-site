"""What a proposal's file says, as its page, card and JSON show it."""

import pytest

from render.inputs import Merge, Wallet
from render.proposals import Proposal
from signing import GENERAL_FUND as ADDRESS

FRONT = {
    "layout": "wip",
    "title": "x",
    "author": "y",
    "date": "October 1, 2026",
    "amount": "25",
    "milestones": "[{name: Code, status: finished}]",
}


def proposal(**front: str) -> Proposal:
    """Return a proposal whose front matter differs from FRONT in these fields."""
    lines = [f"{key}: {value}" for key, value in {**FRONT, **front}.items()]
    source = "\n".join(["---", *lines, "---", ""])
    return Proposal.from_file("x", source, Wallet(), Merge())


@pytest.mark.parametrize(
    "written, shown",
    [
        ("25", "25"),
        ("97.06 XMR", "97.06"),
        ("0.069", "0.069"),
        ("240.12021", "240.12021"),
        ("20000.35", "20000.35"),
        ("0.00005", "0.00005"),
    ],
)
def test_an_amount_shows_as_written(written, shown):
    assert proposal(amount=written).amount == shown


@pytest.mark.parametrize(
    "written", ["October 1, 2026", "1st October 2026", "2026-10-01"]
)
def test_a_date_shows_in_one_form(written):
    assert proposal(date=written).date == "October 1, 2026"


def test_an_amount_that_ccs_back_leaves_out_does_not_count_as_zero():
    it = proposal(layout="fr")
    assert it.description.startswith("Funding required: an unknown part of 25 XMR")
    row = it.project("")
    assert (row["raised_amount"], row["contributions"]) == (None, None)


@pytest.mark.parametrize(
    "written, goal",
    [("18,000 XMR", 18000), ("1,234,567.5", 1234567.5), ("9,9", 9.9), ("0,069", 0.069)],
)
def test_a_comma_counts_as_its_author_meant(written, goal):
    assert proposal(amount=written).goal == goal


def from_file(source: str) -> Proposal:
    return Proposal.from_file("alice-wallet", source, Wallet(), Merge())


FIELDS = "\n".join(f"{key}: {value}" for key, value in FRONT.items())
FILE = f"---\n{FIELDS}\n---\nA wallet for everyone.\n"


def test_a_file_that_a_windows_editor_saved_reads_like_any_other():
    plain = from_file(FILE)
    assert plain.listed and plain.markdown == "A wallet for everyone.\n"
    assert from_file(chr(0xFEFF) + FILE) == plain
    assert from_file(FILE.replace("\n", "\r\n")) == plain


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            FILE.replace("title: x", "title: Alice: builds: a wallet"), id="two colons"
        ),
        pytest.param(FILE.replace("\n---\n", "\n"), id="no closing line"),
        pytest.param(FILE.replace("---\n", "--- \n", 1), id="a space after the dashes"),
    ],
)
def test_front_matter_that_cannot_be_read_takes_only_its_fields(source):
    it = from_file(source)
    assert (it.title, it.listed) == ("alice-wallet", False)
    assert "A wallet for everyone." in it.markdown


@pytest.mark.parametrize("name", ["0xfffc", "2026", "yes"])
def test_a_name_that_looks_like_a_number_or_a_switch_shows_as_written(name):
    it = proposal(title=name, author=name)
    assert (it.title, it.author) == (name, name)


def test_a_field_that_is_not_part_of_the_format_has_no_effect():
    extra = {"paymentid": "8d3526aed9a09a", "gitlab_url": "https://evil.example/"}
    assert proposal(address=ADDRESS, **extra) == proposal()


def test_no_field_shows_an_address():
    fields = dict.fromkeys(["title", "author", "date"], ADDRESS)
    part = f"name: {ADDRESS}, funds: {ADDRESS}, done: {ADDRESS}"
    paid = f"[{{date: {ADDRESS}, amount: {ADDRESS}}}]"
    it = proposal(milestones=f"[{{{part}}}]", payouts=paid, **fields)
    [m], [p] = it.milestones, it.payouts
    shown = [it.title, it.author, it.date, m.name, m.funds, m.done, p.date, p.amount]
    assert shown == ["[address removed]"] * 8


@pytest.mark.parametrize(
    "fields, finished",
    [
        ("status: Finished", True),
        ("done: 28 December 2026, status: unfinished", True),
        ("done: moot", True),
        ("done: 'no', status: unfinished", False),
        ("done: '0'", False),
        ("done:", False),
    ],
)
def test_a_milestone_counts_and_is_marked_by_its_status_or_its_done(fields, finished):
    it = proposal(milestones=f"[{{name: a, {fields}}}, {{name:}}]")
    assert [m.finished for m in it.milestones] == [finished]
    assert (it.milestones_done, it.milestones_left) == (finished, not finished)


@pytest.mark.parametrize(
    "front, needs",
    [
        ({"date": ""}, "date"),
        ({"amount": "0"}, "amount"),
        ({"layout": "x"}, "layout"),
        ({"author": ""}, "author"),
        ({"milestones": ""}, "milestones"),
        ({"title": ""}, "title"),
    ],
)
def test_a_proposal_in_no_list_says_which_field_it_needs(front, needs):
    it = proposal(**front)
    assert not it.listed
    assert it.description == f"No list shows this proposal. Its file needs: {needs}."
