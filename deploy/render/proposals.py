"""Proposals, and ccs-back's rules for them."""

import html
import math
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Self
from urllib.parse import quote

import yaml  # type: ignore[import-untyped]

from checks.addresses import redact
from render.inputs import REPO, Merge, Wallet, page_file

LAYOUTS = {"fr": "funding-required", "wip": "work-in-progress", "cp": "completed"}

# ccs-back lists a proposal only when all of these are filled in.
REQUIRED = ("amount", "author", "date", "layout", "milestones", "title")

LEADING_NUMBER = re.compile(r"\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")
ORDINAL = re.compile(r"(\d)(st|nd|rd|th)\b")
FINISHED = re.compile(r"finished|completed|done", re.I)
# what ccs-back takes for a milestone that is not done
NOT_DONE = re.compile(r"no|false|0|", re.I)
# as "18,000", where every other comma is a decimal mark
THOUSANDS = re.compile(r"[1-9]\d{0,2}(,\d{3})+(?![\d,])")
# The date formats proposals use, all of which ccs-back's strtotime reads.
DATE_FORMS = (
    "%B %d %Y",
    "%d %B %Y",
    "%b %d %Y",
    "%d %b %Y",
    "%m/%d/%Y",
    "%B %Y",
    "%Y-%m-%d",
)
# characters, about four times the longest front matter of any proposal, so
# its fields and lists stay short however it is written
FRONT_CAP = 10_000


@dataclass(frozen=True)
class Milestone:
    name: str
    funds: str
    done: str
    finished: bool


@dataclass(frozen=True)
class Payout:
    date: str
    amount: str


@dataclass(frozen=True)
class Proposal:
    slug: str
    stage: str  # A value of LAYOUTS, or "unlisted"
    missing: list[str]  # Each required field that is empty
    title: str
    author: str
    day: datetime | None
    date: str
    goal: float
    amount: str
    raised: str
    contributions: int | None
    address: str
    milestones: list[Milestone]
    payouts: list[Payout]
    merge: Merge
    markdown: str

    @classmethod
    def from_file(cls, slug: str, source: str, wallet: Wallet, merge: Merge) -> Self:
        front, markdown = split_front_matter(source)
        stage = LAYOUTS.get(field(front, "layout"), "unlisted")
        missing = [key for key in REQUIRED if not present(front.get(key))]
        if missing:
            stage = "unlisted"
        day = parse_date(field(front, "date"))
        goal = number(field(front, "amount"))
        return cls(
            slug=slug,
            stage=stage,
            missing=missing,
            title=redact(field(front, "title")) or redact(slug),
            author=redact(field(front, "author")),
            day=day,
            date=shown_date(day) if day else redact(field(front, "date")),
            goal=goal,
            amount=shown_number(goal) or redact(field(front, "amount")),
            raised=wallet.raised,
            contributions=int(wallet.contributions) if wallet.contributions else None,
            address=wallet.address,
            milestones=[
                m
                for m in map(milestone, maps(front.get("milestones")))
                if m.name or m.funds or m.done
            ],
            payouts=[
                p for p in map(payout, maps(front.get("payouts"))) if p.date or p.amount
            ],
            merge=merge,
            markdown=markdown,
        )

    @property
    def listed(self) -> bool:
        return self.stage != "unlisted"

    @property
    def url(self) -> str:
        return f"/{quote(self.file)}"

    @property
    def file(self) -> str:
        return page_file(self.slug)

    @property
    def opened(self) -> datetime | None:
        """The day it was merged, or else the one its author wrote."""
        return parse_date(self.merge.day) or self.day

    @property
    def gitlab_url(self) -> str:
        """The merge request that added the file, or else the file's history."""
        if self.merge.number:
            return f"{REPO}/-/merge_requests/{self.merge.number}"
        return f"{REPO}/-/commits/master/{quote(self.slug)}.md"

    @property
    def milestones_done(self) -> int:
        return sum(m.finished for m in self.milestones)

    @property
    def milestones_left(self) -> int:
        return len(self.milestones) - self.milestones_done

    @property
    def description(self) -> str:
        """The line a link preview shows under the title."""
        if self.funding:
            state = f"Funding required: {self.raised} of {self.amount} XMR raised"
        elif self.in_progress:
            done = f"{self.milestones_done} of {len(self.milestones)} milestones done"
            state = f"Work in progress: {self.amount} XMR funded, {done}"
        elif self.completed:
            state = f"Completed: {self.amount} XMR funded"
        else:
            fields = ", ".join(self.missing or ["layout"])
            return f"No list shows this proposal. Its file needs: {fields}."
        return f"{state}. By {self.author}."

    @property
    def funding(self) -> bool:
        return self.stage == "funding-required"

    @property
    def in_progress(self) -> bool:
        return self.stage == "work-in-progress"

    @property
    def completed(self) -> bool:
        return self.stage == "completed"

    @property
    def percent(self) -> int:
        """Percent funded, rounded half up like ccs-back's percentage_funded."""
        if not self.goal:
            return 0
        # Capped before rounding, so a tiny goal cannot overflow.
        return int(min(100.0, number(self.raised) * 100 / self.goal) + 0.5)

    @property
    def fully_funded(self) -> bool:
        return self.funding and self.goal > 0 and number(self.raised) >= self.goal

    @property
    def open(self) -> bool:
        """Whether the proposal takes donations."""
        return self.funding and not self.fully_funded and bool(self.address)

    @property
    def address_missing(self) -> bool:
        return self.funding and not self.fully_funded and not self.address

    def project(self, site_url: str) -> dict:
        """Return the row ccs-back's /index.php/projects gives, and the page."""
        return {
            "address": self.address or None,
            "author": php_escape(self.author),
            "contributions": self.contributions,
            "date": php_escape(self.date),
            "percentage_funded": self.percent,
            "raised_amount": (
                None if self.contributions is None else number(self.raised)
            ),
            "state": self.stage.upper(),
            "target_amount": round(self.goal, 2),
            "title": php_escape(self.title),
            # its escapes can complete an address that the file name does not show
            "page": redact(site_url + self.url),
        }


class Loader(yaml.BaseLoader):
    """BaseLoader, so every value stays a string, and 0xfffc is not read as 65532."""

    def compose_node(self, parent, index):
        # no alias, so front matter holds no more than it spells out
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("an alias")
        return super().compose_node(parent, index)


def split_front_matter(source: str) -> tuple[dict, str]:
    """Split a proposal into its front matter and body.

    Front matter that does not parse, or is longer than FRONT_CAP, counts as none.
    """
    lines = source.removeprefix(chr(0xFEFF)).replace("\r\n", "\n").split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        return {}, source
    end = lines.index("---", 1)
    text = "\n".join(lines[1:end])
    try:
        front = yaml.load(text, Loader=Loader) if len(text) <= FRONT_CAP else None
    except (yaml.YAMLError, RecursionError):  # Deep nesting raises RecursionError
        front = None
    return front if isinstance(front, dict) else {}, "\n".join(lines[end + 1 :])


def field(front: dict, key: str) -> str:
    """Return a front matter value as text; lists and maps count as empty."""
    value = front.get(key)
    return value.strip() if isinstance(value, str) else ""


def present(value: object) -> bool:
    """Mirror PHP's !empty(), as ccs-back uses it: "" and "0" count as empty."""
    return bool(value) and value != "0"


def maps(value: object) -> list[dict]:
    """Return the maps in a front matter list, such as the milestones."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def milestone(item: dict) -> Milestone:
    return Milestone(
        name=redact(field(item, "name")),
        funds=redact(field(item, "funds")),
        done=redact(field(item, "done")),
        finished=bool(
            FINISHED.fullmatch(field(item, "status"))
            or not NOT_DONE.fullmatch(field(item, "done"))
        ),
    )


def payout(item: dict) -> Payout:
    return Payout(
        date=redact(field(item, "date")), amount=redact(field(item, "amount"))
    )


def php_escape(text: str) -> str:
    """Escape text the way ccs-back's htmlspecialchars(ENT_QUOTES) does."""
    return html.escape(text).replace("&#x27;", "&#039;")


def number(text: str) -> float:
    """Read the leading number like PHP's floatval, so "97.06 XMR" is 97.06."""
    comma = "" if THOUSANDS.match(text) else "."
    match = LEADING_NUMBER.match(text.replace(",", comma))
    value = float(match.group()) if match else 0.0
    return value if math.isfinite(value) and value > 0 else 0.0


def shown_number(value: float) -> str:
    """Format an amount with no more decimals than it has: 97.06, 25, 199.265."""
    return f"{Decimal(repr(value)).normalize():f}" if value else ""


def parse_date(text: str) -> datetime | None:
    cleaned = " ".join(ORDINAL.sub(r"\1", text.replace(",", " ")).split())
    for form in DATE_FORMS:
        try:
            return datetime.strptime(cleaned, form)
        except ValueError:
            continue
    return None


def shown_date(day: datetime) -> str:
    """Format a date the way ccs-back does: October 1, 2026."""
    return f"{day:%B} {day.day}, {day.year}"
