"""The monitor warns 30 days before a signer's key can no longer sign."""

import pytest

from guards.common import Reject
from guards.keys import expiring


def export(keys, tmp_path, name):
    return keys.keyring(tmp_path / f"{name}.gpg", name)


def fingerprint(keys, name):
    listing = keys.gpg("--with-colons", "--list-keys", name).decode().splitlines()
    return next(line.split(":")[9] for line in listing if line.startswith("fpr:"))


def test_key_expiring_within_30_days_is_named(keys, tmp_path):
    keys.gpg("--quick-gen-key", "soon-expiring", "ed25519", "sign", "10d")
    with pytest.raises(Reject, match="soon-expiring: 20"):
        expiring([export(keys, tmp_path, "soon-expiring")])


def test_primary_key_expiring_ends_its_subkeys_signing(keys, tmp_path):
    keys.gpg("--quick-gen-key", "cert-only", "ed25519", "cert", "10d")
    key = fingerprint(keys, "cert-only")
    keys.gpg("--quick-add-key", key, "ed25519", "sign", "never")
    with pytest.raises(Reject, match="cert-only: 20"):
        expiring([export(keys, tmp_path, "cert-only")])


def test_signing_subkey_expiring_ends_its_signatures(keys, tmp_path):
    keys.gpg("--quick-gen-key", "subkey-signs", "ed25519", "sign,cert", "2y")
    key = fingerprint(keys, "subkey-signs")
    keys.gpg("--quick-add-key", key, "ed25519", "sign", "10d")
    with pytest.raises(Reject, match="subkey-signs: 20"):
        expiring([export(keys, tmp_path, "subkey-signs")])


def test_expired_subkey_after_a_rotation_passes(keys, tmp_path):
    past = ["--faked-system-time", "20250101T000000"]
    keys.gpg(*past, "--quick-gen-key", "rotated", "ed25519", "cert", "never")
    key = fingerprint(keys, "rotated")
    keys.gpg(*past, "--quick-add-key", key, "ed25519", "sign", "1d")
    keys.gpg("--quick-add-key", key, "ed25519", "sign", "never")
    expiring([export(keys, tmp_path, "rotated")])


def test_signer_whose_signing_keys_all_expired_is_named(keys, tmp_path):
    past = ["--faked-system-time", "20250101T000000"]
    keys.gpg(*past, "--quick-gen-key", "all-expired", "ed25519", "cert", "never")
    key = fingerprint(keys, "all-expired")
    keys.gpg(*past, "--quick-add-key", key, "ed25519", "sign", "1d")
    with pytest.raises(Reject, match="all-expired: 2025"):
        expiring([export(keys, tmp_path, "all-expired")])


def test_keys_that_never_expire_pass(release_keyring, tmp_path):
    expiring([release_keyring, tmp_path / "not-placed-yet.gpg"])
