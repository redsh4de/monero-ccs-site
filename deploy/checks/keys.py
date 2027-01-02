"""Signing keys: which of a keyring's keys signed some bytes."""

import os
import subprocess

# gpgv status lines that start or settle one signature's verdict
VERDICTS = {"NEWSIG", "GOODSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG", "BADSIG", "ERRSIG"}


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
