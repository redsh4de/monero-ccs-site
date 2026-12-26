"""The backend's pushed values, the signed address list, and the pins."""

import os
import re
import time
from collections import Counter

import qr
import safety
from guards.common import LIST_CAP, Reject, lines, read_capped
from guards.keys import signers


VALUES_CAP = 1_000_000
AHEAD = 300  # seconds a push's time may run ahead of this clock

ADDRESS = safety.ADDRESS.pattern
NAME = r"[A-Za-z0-9._~%-]{1,750}"
VALUE = re.compile(
    rf"proposal (?P<name>{NAME}) raised=[0-9]{{1,12}}(\.[0-9]{{1,12}})?"
    rf" contributions=[0-9]{{1,9}} address=(?P<address>{ADDRESS}|-)"
)
GITLAB = re.compile(r"gitlab sha256=[0-9a-f]{64}")
UPDATED = re.compile(r"updated ([0-9]{10})")
ROWS = (VALUE, GITLAB, UPDATED)
PIN = re.compile(rf"pin (?P<name>{NAME}) (?P<address>{ADDRESS})")
LISTED = re.compile(
    rf"(?P<fund>general-fund )?(?P<address>{ADDRESS}) (?P<code>[A-Za-z0-9+/=]+)"
)


def checked(path: str, applied: str, list_path: str) -> str:
    """Return the pushed values and then their pins, or refuse them."""
    if not os.path.exists(path):
        raise Reject(None)
    last, pins = read_applied(read_capped(applied, VALUES_CAP, "applied values"))
    data = read_capped(path, VALUES_CAP, "values")
    text = check_values(data, last, int(time.time()))
    kept = keep_pins(text, proposal_addresses(list_path), pins)
    text += "".join(sorted(f"pin {n} {a}\n" for a, n in kept.items()))
    # apply reads them back with the same cap
    if len(text) > VALUES_CAP:
        raise Reject(f"values: over {VALUES_CAP:,} bytes with their pins")
    return text


def check_values(data: bytes, last: int, now: int) -> str:
    """Return the pushed values with every repeated proposal dropped.

    A file no newer than the last one applied is refused silently.
    """
    rows = lines(data, "values")
    updated = UPDATED.fullmatch(rows[-1]) if rows else None
    if not updated or int(updated[1]) > now + AHEAD:
        raise Reject("values: the updated line is missing or in the future")
    if int(updated[1]) <= last:
        raise Reject(None)
    matched = all(any(p.fullmatch(row) for p in ROWS) for row in rows)
    gitlab = sum(row.startswith("gitlab ") for row in rows)
    times = sum(row.startswith("updated ") for row in rows)
    if not matched or gitlab > 1 or times != 1:
        raise Reject("values: a line doesn't match")
    values = [VALUE.fullmatch(row) for row in rows]
    names = Counter(value["name"] for value in values if value)
    kept = [r for r, v in zip(rows, values) if not v or names[v["name"]] == 1]
    return "".join(row + "\n" for row in kept)


def check_addresses(keyring: str, path: str) -> str:
    """Return the address list if a key in the keyring signed it and it is well formed."""
    data = read_capped(path, LIST_CAP, "address list")
    if not signers(keyring, path + ".asc", data):
        raise Reject("address list: a signature is bad or missing")
    listed = list_rows(data)
    if sum(bool(row["fund"]) for row in listed) != 1:
        raise Reject("address list: malformed")
    if not all(qr.modules(row["code"]) for row in listed):
        raise Reject("address list: a QR code is malformed")
    return data.decode("ascii")


def list_rows(data: bytes) -> list[re.Match[str]]:
    """Return the address list's rows, refusing a malformed one."""
    rows = lines(data, "address list")
    listed = [row for row in map(LISTED.fullmatch, rows) if row]
    if len(listed) < len(rows):
        raise Reject("address list: malformed")
    return listed


def read_list(path: str) -> list[re.Match[str]]:
    """Return the verified list's rows."""
    return list_rows(read_capped(path, LIST_CAP, "address list"))


def proposal_addresses(path: str) -> set[str]:
    """Return the verified list's addresses for proposals."""
    return {row["address"] for row in read_list(path) if not row["fund"]}


def read_applied(data: bytes) -> tuple[int, dict[str, str]]:
    """Return the applied values' time, and each pinned address with its proposal."""
    rows = lines(data, "applied values")
    times = [int(m[1]) for m in map(UPDATED.fullmatch, rows) if m]
    pin_rows = [row for row in rows if row.startswith("pin ")]
    pins = [pin for pin in map(PIN.fullmatch, pin_rows) if pin]
    if len(pins) < len(pin_rows):
        raise Reject("applied values: a pin is malformed")
    return (times or [0])[-1], {pin["address"]: pin["name"] for pin in pins}


def keep_pins(values: str, addresses: set[str], pins: dict[str, str]) -> dict[str, str]:
    """Return the pins, with one added for each listed address the values show.

    Refuse values that show:
    - a pinned address for another proposal
    - for a pinned proposal, a listed address it isn't pinned to

    A pin counts only while the list holds its address, but it stays in the file.
    """
    kept = dict(pins)
    held = {name for address, name in pins.items() if address in addresses}
    for value in map(VALUE.fullmatch, values.split("\n")):
        if not value or value["address"] not in addresses:
            continue
        name, address = value["name"], value["address"]
        if kept.setdefault(address, name) != name:
            raise Reject(f"values: {name} shows the address of {kept[address]}")
        if name in held and pins.get(address) != name:
            raise Reject(f"values: {name} moves off its address")
    return kept


def apply_list(data: bytes, addresses: set[str]) -> str:
    """Return checked values without pins, with each unlisted or unpinned address as -.

    Refuse a line that checked() never returns.
    """
    shown = ""
    pins = {a: name for a, name in read_applied(data)[1].items() if a in addresses}
    for row in lines(data, "values"):
        value = VALUE.fullmatch(row)
        if value and pins.get(value["address"]) != value["name"]:
            row = row[: value.start("address")] + "-"
        elif not value and not any(p.fullmatch(row) for p in (*ROWS, PIN)):
            raise Reject("values: a line doesn't match")
        if not row.startswith("pin "):
            shown += row + "\n"
    return shown
