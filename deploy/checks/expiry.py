"""Signing keys that expire soon, or are missing."""

import os
import re
import subprocess
import tempfile
import time

from checks.common import Reject

EXPIRY_NOTICE = 30 * 86_400
NEVER = 2**62
# the fields of a row that gpg --with-colons prints
KIND, VALIDITY, EXPIRES, USER_ID, CAPABILITIES = 0, 1, 6, 9, 11


def expiring(keyrings: list[str]) -> None:
    """Refuse when a key's signatures could stop verifying within 30 days."""
    missing = [k for k in keyrings if not os.path.exists(k) or not os.path.getsize(k)]
    if missing:
        raise Reject(f"keys: no keyring in {' '.join(missing)}")
    # the monitor has no home gpg could write to
    with tempfile.TemporaryDirectory() as home:
        command = ["gpg", "--homedir", home, "--batch", "--with-colons"]
        # gpgv reads no armor, so a listing that did could leave out a key it trusts
        command += ["--no-armor", "--show-keys", *keyrings]
        run = subprocess.run(command, capture_output=True, text=True, check=False)
    if run.returncode != 0:
        raise Reject("keys: gpg can't read the keyrings")
    blocks = re.split(r"\n(?=pub:)", run.stdout)
    now = time.time()
    soon = [key for key in (expiring_key(b, now) for b in blocks) if key]
    if soon:
        raise Reject("keys expire: " + "; ".join(soon))


def expiring_key(block: str, now: float) -> str | None:
    """Return "owner: day" if the key's signatures could stop verifying within 30 days."""
    rows = [line.split(":") for line in block.splitlines()]
    if not rows or rows[0][KIND] != "pub" or rows[0][VALIDITY] == "r":
        return None
    keys = [row for row in rows if row[KIND] in ("pub", "sub") and row[VALIDITY] != "r"]
    signing = [row for row in keys if "s" in row[CAPABILITIES]]
    if not signing:
        return None
    # a signature stops verifying when its signing key or the primary key
    # expires. A rotation leaves expired subkeys behind, which sign no more
    valid = [row for row in signing if row[VALIDITY] != "e"]
    until = min(int(row[EXPIRES] or NEVER) for row in [rows[0], *(valid or signing)])
    if until >= now + EXPIRY_NOTICE:
        return None
    owner = next((row[USER_ID] for row in rows if row[KIND] == "uid"), "?")
    day = time.strftime("%Y-%m-%d", time.gmtime(until))
    return f"{owner}: {day}"
