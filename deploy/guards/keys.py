"""Signing keys: which of them signed some bytes, and which expire soon."""

import os
import re
import subprocess
import tempfile
import time

from guards.common import Reject

# gpgv status lines that start or settle one signature's verdict
VERDICTS = {"NEWSIG", "GOODSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG", "BADSIG", "ERRSIG"}

EXPIRY_NOTICE = 30 * 86_400
NEVER = 2**62
# the fields of a row that gpg --with-colons prints
KIND, VALIDITY, EXPIRES, USER_ID, CAPABILITIES = 0, 1, 6, 9, 11


def signers(keyring: str, signature: str, signed: bytes) -> set[str] | None:
    """Return the primary fingerprints of the keyring's keys that signed the bytes.

    - A bad signature from a key in the keyring returns None: the bytes changed.
    - A signature from any other key, or an expired or revoked one, is skipped.
    """
    # gpgv looks up a bare name in ~/.gnupg
    keyring = os.path.abspath(keyring)
    command = ["gpgv", "--status-fd", "1", "--keyring", keyring, signature, "-"]
    # gpgv fails when any one signature cannot be checked, so its status lines decide
    run = subprocess.run(command, input=signed, capture_output=True, check=False)
    good, found = False, set()
    for line in run.stdout.decode("ascii", "replace").split("\n"):
        fields = line.split(" ")
        if len(fields) < 2 or fields[0] != "[GNUPG:]":
            continue
        if fields[1] == "BADSIG":
            return None
        if fields[1] in VERDICTS:
            good = fields[1] == "GOODSIG"
        elif fields[1] == "VALIDSIG" and good:
            # the twelfth field is the primary key's fingerprint
            if len(fields) < 12:
                return None
            found.add(fields[11])
    return found


def expiring(keyrings: list[str]) -> None:
    """Refuse when a key's signatures could stop verifying within 30 days."""
    # a keyring not placed yet is left to the checks that need it
    placed = [keyring for keyring in keyrings if os.path.exists(keyring)]
    if not placed:
        return
    # the monitor has no home gpg could write to
    with tempfile.TemporaryDirectory() as home:
        command = ["gpg", "--homedir", home, "--batch", "--with-colons"]
        # gpgv reads no armor, so a listing that did could leave out a key it trusts
        command += ["--no-armor", "--show-keys", *placed]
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
