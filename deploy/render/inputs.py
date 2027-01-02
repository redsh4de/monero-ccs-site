"""Reading the render's input folder, whose files render/README.md lists."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from checks.addresses import clean, is_address, redact, unlisted

GITLAB = "https://repo.getmonero.org/"
REPO = f"{GITLAB}monero-project/ccs-proposals"


@dataclass(frozen=True)
class Wallet:
    """One proposal's checked values from the backend, or what shows without them."""

    raised: str = "an unknown part"
    contributions: str = ""
    address: str = ""


@dataclass(frozen=True)
class Merge:
    """How a proposal's file came to its name, as far as the history tells."""

    number: str = ""  # The merge request that added it
    day: str = ""  # When that was merged
    former: tuple[str, ...] = ()  # The file names it had before


@dataclass(frozen=True)
class Inputs:
    proposals: dict[str, str]  # File name without .md, to the file's text
    wallets: dict[str, Wallet]  # Proposal id, to its values
    merged: dict[str, Merge]  # File name, to how it came to it
    merge_requests: list[dict]  # What the render reads of each open merge request
    general_fund: str  # The General Fund's address, or ""
    site_url: str
    qr_codes: dict[str, str]  # Address, to its QR code from the signed list


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def page_file(slug: str) -> str:
    """Return where a proposal's page goes in the site."""
    return f"proposals/{slug}.html"


def usable_name(stem: str) -> bool:
    """Return True if the name prints, fits a file system, and ends no address."""
    path = page_file(stem)
    return (
        # on one line, so every list of files can hold it
        stem.isprintable()
        # the longest file name Linux file systems take, in bytes, with .html
        and len(stem.encode()) <= 255 - len(".html")
        # as checks/site.py reads the path, so .html cannot complete an address
        and not any(unlisted(path, set(), 0))
    )


def proposal_files(folder: Path) -> list[Path]:
    """Return the root .md files that can become pages."""
    # no symlinks, so a link in the repo cannot pull a server file into a page
    return sorted(
        path
        for path in folder.glob("*.md")
        if path.is_file() and not path.is_symlink() and usable_name(path.stem)
    )


def read_wallets(path: Path) -> dict[str, Wallet]:
    """Read the values file's proposal lines, each field by its name."""
    wallets = {}
    for line in read_text(path).splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "proposal":
            name, *pairs = rest.split(" ")
            fields = dict(pair.split("=", 1) for pair in pairs)
            address = fields["address"]
            wallets[name] = Wallet(
                fields["raised"],
                fields["contributions"],
                address if is_address(address) else "",
            )
    return wallets


def read_addresses(path: Path) -> tuple[str, dict[str, str]]:
    """Return the General Fund's address, or "", and each address's QR code."""
    general_fund = ""
    qr_codes = {}
    for line in read_text(path).splitlines():
        parts = line.removeprefix("general-fund ").split(" ")
        if len(parts) != 2 or not is_address(parts[0]):
            continue
        qr_codes[parts[0]] = parts[1]
        if line.startswith("general-fund "):
            general_fund = parts[0]
    return general_fund, qr_codes


def read_merged(path: Path) -> Iterator[tuple[str, Merge]]:
    """Yield the file name in each line of merged.tsv, and how it came to it."""
    # export_tree ends each line with \n, and a name may hold U+2028 and the like
    for line in read_text(path).split("\n")[:-1]:
        number, day, name, *former = line.split("\t")
        yield name, Merge(number, day, tuple(former))


def read_merge_requests(folder: Path) -> list[dict]:
    """Return what the render reads of each open merge request, in GitLab's order."""
    entries = json.loads(read_text(folder / "open.json"))
    # merge_requests.py writes nothing else, so anything else is corrupt, not no ideas
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError("open.json: not a list of merge requests")
    mrs = []
    # anyone can open a merge request, so its text is redacted
    for mr in entries:
        adds = mr.get("adds")
        name = str(adds[0]) if isinstance(adds, list) and len(adds) == 1 else ""
        # its length is checked first, as a long path takes long to redact
        usable = name and usable_name(name.removesuffix(".md"))
        mrs.append(
            {
                "iid": mr.get("iid"),
                "title": redact(str(mr.get("title") or "")),
                "author": redact(str(mr.get("author") or "")),
                "web_url": clean(str(mr.get("web_url") or "")),
                "created_at": clean(str(mr.get("created_at") or "")),
                "adds": [redact(name)] if usable else [],
                "upvotes": mr.get("upvotes", 0),
                "downvotes": mr.get("downvotes", 0),
            }
        )
    return mrs


def read(folder: Path) -> Inputs:
    general_fund, qr_codes = read_addresses(folder / "addresses")
    return Inputs(
        proposals={
            path.stem: read_text(path) for path in proposal_files(folder / "proposals")
        },
        wallets=read_wallets(folder / "values"),
        merged=dict(read_merged(folder / "mr" / "merged.tsv")),
        merge_requests=read_merge_requests(folder / "mr"),
        general_fund=general_fund,
        site_url=read_text(folder / "site").strip(),
        qr_codes=qr_codes,
    )
