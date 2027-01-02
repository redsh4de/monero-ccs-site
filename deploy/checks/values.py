"""The backend's pushed values, and the pins that tie each address to a proposal."""

import os
import re
import time
from collections import Counter

from checks import address_list
from checks.addresses import ADDRESS
from checks.common import Reject, lines, read_capped

VALUES_CAP = 1_000_000
AHEAD = 300  # seconds a push's time may run ahead of this clock

NAME = r"[A-Za-z0-9._~%-]{1,750}"
VALUE = re.compile(
    rf"proposal (?P<name>{NAME}) raised=[0-9]{{1,12}}(\.[0-9]{{1,12}})?"
    rf" contributions=[0-9]{{1,9}} address=(?P<address>{ADDRESS.pattern}|-)"
)
GITLAB = re.compile(r"gitlab sha256=[0-9a-f]{64}")
UPDATED = re.compile(r"updated ([0-9]{10})")
ROWS = (VALUE, GITLAB, UPDATED)
PIN = re.compile(rf"pin (?P<name>{NAME}) (?P<address>{ADDRESS.pattern})")


def checked(path: str, applied: str, list_path: str) -> str:
    """Return the pushed values and then their pins, or refuse them."""
    if not os.path.exists(path):
        raise Reject(None)
    last, pins = read_applied(read_capped(applied, VALUES_CAP, "applied values"))
    data = read_capped(path, VALUES_CAP, "values")
    text = check_values(data, last, int(time.time()))
    kept = keep_pins(text, address_list.for_proposals(list_path), pins)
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
    """Return the pins, with one added for each listed address that one proposal shows.

    An address pinned to another proposal gets none, nor does a second listed address
    of a pinned proposal, so apply_list() closes that box.

    A pin counts only while the list holds its address, but it stays in the file.
    """
    rows = [row for row in map(VALUE.fullmatch, values.split("\n")) if row]
    shown = Counter(row["address"] for row in rows)
    held = {name for address, name in pins.items() if address in addresses}
    new = {
        row["address"]: row["name"]
        for row in rows
        if row["address"] in addresses - pins.keys()
        and shown[row["address"]] == 1
        and row["name"] not in held
    }
    return {**pins, **new}


def moved_addresses(applied: bytes) -> list[str]:
    """Return what the applied values show against their pins, one text a proposal."""
    _, pins = read_applied(applied)
    moved = []
    for row in map(VALUE.fullmatch, lines(applied, "applied values")):
        if not row or row["address"] == "-":
            continue
        name, owner = row["name"], pins.get(row["address"])
        if owner and owner != name:
            moved.append(f"{name} shows the address of {owner}")
        elif not owner and name in pins.values():
            moved.append(f"{name} moves off its address")
    return moved


def apply_list(data: bytes, addresses: set[str]) -> str:
    """Return the checked values' proposals, each unlisted or unpinned address as -.

    Refuse a line that checked() never returns.
    """
    shown = ""
    pins = {a: name for a, name in read_applied(data)[1].items() if a in addresses}
    for row in lines(data, "values"):
        value = VALUE.fullmatch(row)
        if value:
            tied = pins.get(value["address"]) == value["name"]
            shown += (row if tied else row[: value.start("address")] + "-") + "\n"
        elif not any(p.fullmatch(row) for p in (GITLAB, UPDATED, PIN)):
            raise Reject("values: a line doesn't match")
    return shown
