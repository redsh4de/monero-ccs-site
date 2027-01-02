"""Everything the pages show, built from the input."""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

from render.inputs import Inputs, Merge, Wallet, usable_name
from render.proposals import Proposal, shown_date
from shared.config import GITLAB

HOME_CARDS = 4


@dataclass(frozen=True)
class Idea:
    title: str
    author: str
    url: str
    date: str
    upvotes: int
    downvotes: int

    # Read by the card template, like a proposal's fields.
    stage = "idea"
    amount = ""
    listed = False


@dataclass(frozen=True)
class Site:
    proposals: list[Proposal]  # Every proposal file, newest first
    ideas: list[Idea]
    general_fund: str  # Its address, or ""

    @property
    def listed(self) -> list[Proposal]:
        return [proposal for proposal in self.proposals if proposal.listed]

    def in_stage(self, name: str) -> list[Proposal]:
        return [proposal for proposal in self.listed if proposal.stage == name]

    @property
    def stage_pages(self) -> dict[str, list[Proposal] | list[Idea]]:
        """Each stage page's path, also its template's name, mapped to its cards."""
        return {
            "ideas": self.ideas,
            "funding-required": self.in_stage("funding-required"),
            "work-in-progress": self.in_stage("work-in-progress"),
            "completed-proposals": self.in_stage("completed"),
        }

    @property
    def counts(self) -> dict[str, int]:
        return {page: len(cards) for page, cards in self.stage_pages.items()}

    @property
    def home(self) -> dict:
        funding = [proposal for proposal in self.listed if proposal.funding]
        return {
            "needs_funding": [p for p in funding if not p.fully_funded][:HOME_CARDS],
            "funding_count": len(funding),
            "see_all": len(funding) > HOME_CARDS,
        }

    @property
    def moved(self) -> dict[str, Proposal]:
        """Each name that a renamed proposal had, mapped to the proposal."""
        names = {
            name.removesuffix(".md"): proposal
            for proposal in self.proposals
            for name in proposal.merge.former
            if is_new_proposal(name)
        }
        taken = {proposal.slug for proposal in self.proposals}
        return {n: p for n, p in names.items() if n not in taken and usable_name(n)}

    @property
    def addresses_shown(self) -> set[str]:
        """The addresses that need a QR code."""
        shown = {proposal.address for proposal in self.proposals if proposal.open}
        return (shown | {self.general_fund}) - {""}


def newest_first(proposal: Proposal) -> tuple[int, int, str]:
    """Sort key: dated proposals newest first, then the rest by name."""
    if proposal.day is None:
        return (1, 0, proposal.slug)
    return (0, -proposal.day.toordinal(), proposal.slug)


def is_new_proposal(name: str) -> bool:
    return name.endswith(".md") and len(name) > 3 and "/" not in name


def open_ideas(merge_requests: list[dict], slugs: set[str]) -> list[Idea]:
    """Return the ideas among the open merge requests, in GitLab's order."""
    ideas = []
    for mr in merge_requests:
        if len(mr["adds"]) != 1:
            continue
        name = mr["adds"][0]
        slug = name.removesuffix(".md")
        if not is_new_proposal(name) or slug in slugs:
            continue
        try:
            created = datetime.fromisoformat(mr["created_at"])
        except ValueError:
            continue
        ideas.append(
            Idea(
                title=mr["title"],
                author=mr["author"],
                url=mr["web_url"] if mr["web_url"].startswith(GITLAB) else "",
                date=shown_date(created),
                upvotes=mr["upvotes"],
                downvotes=mr["downvotes"],
            )
        )
    return ideas


def build(inputs: Inputs) -> Site:
    proposals = [
        Proposal.from_file(
            slug,
            source,
            inputs.wallets.get(quote(slug, safe=""), Wallet()),
            inputs.merged.get(f"{slug}.md", Merge()),
        )
        for slug, source in inputs.proposals.items()
    ]
    return Site(
        proposals=sorted(proposals, key=newest_first),
        ideas=open_ideas(inputs.merge_requests, set(inputs.proposals)),
        general_fund=inputs.general_fund,
    )
