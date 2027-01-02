"""The signed address list: each donation address and its QR code."""

import re

from checks import qr
from checks.addresses import ADDRESS, is_checksummed
from checks.common import LIST_CAP, Reject, lines, read_capped
from checks.keys import signers

LISTED = re.compile(
    rf"(?P<fund>general-fund )?(?P<address>{ADDRESS.pattern}) (?P<code>[A-Za-z0-9+/=]+)"
)


def check(keyring: str, path: str) -> str:
    """Return the address list if a key in the keyring signed it and it is well formed."""
    data = read_capped(path, LIST_CAP, "address list")
    if not signers(keyring, path + ".asc", data):
        raise Reject("address list: a signature is bad or missing")
    listed = rows_of(data)
    if sum(bool(row["fund"]) for row in listed) != 1:
        raise Reject("address list: malformed")
    if not all(is_checksummed(row["address"]) for row in listed):
        raise Reject("address list: an address's checksum is wrong")
    if not all(qr.modules(row["code"]) for row in listed):
        raise Reject("address list: a QR code is malformed")
    return data.decode("ascii")


def rows_of(data: bytes) -> list[re.Match[str]]:
    """Return the address list's rows, refusing a malformed one."""
    rows = lines(data, "address list")
    listed = [row for row in map(LISTED.fullmatch, rows) if row]
    if len(listed) < len(rows):
        raise Reject("address list: malformed")
    return listed


def read(path: str) -> list[re.Match[str]]:
    """Return the verified list's rows."""
    return rows_of(read_capped(path, LIST_CAP, "address list"))


def for_proposals(path: str) -> set[str]:
    """Return the verified list's addresses for proposals."""
    return {row["address"] for row in read(path) if not row["fund"]}
