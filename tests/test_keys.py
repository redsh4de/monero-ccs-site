"""The monitor warns 30 days before a signer's key can no longer sign."""

import pytest

from checks.common import Reject
from checks.expiry import expiring


def export(keys, tmp_path, name):
    return keys.keyring(tmp_path / f"{name}.gpg", name)


def test_key_expiring_within_30_days_is_named(keys, tmp_path):
    keys.gpg("--quick-gen-key", "soon-expiring", "ed25519", "sign", "29d")
    with pytest.raises(Reject, match="soon-expiring: 20"):
        expiring([export(keys, tmp_path, "soon-expiring")])


def test_key_expiring_after_30_days_passes(keys, tmp_path):
    keys.gpg("--quick-gen-key", "later", "ed25519", "sign", "31d")
    expiring([export(keys, tmp_path, "later")])


def test_a_missing_or_empty_keyring_is_refused(keys, tmp_path):
    placed = export(keys, tmp_path, "later")
    (tmp_path / "empty.gpg").touch()
    for name in ["missing.gpg", "empty.gpg"]:
        with pytest.raises(Reject, match=f"no keyring in .*{name}"):
            expiring([placed, str(tmp_path / name)])


def test_a_keyring_gpg_cannot_read_is_refused(tmp_path):
    (tmp_path / "broken.gpg").write_text("not a keyring\n")
    with pytest.raises(Reject, match="can't read"):
        expiring([str(tmp_path / "broken.gpg")])


def test_an_armored_key_cannot_hide_the_others(keys, tmp_path):
    """gpgv skips the unknown packet it is in, and trusts the key that follows."""
    keys.gpg("--quick-gen-key", "in-armor", "ed25519", "sign", "31d")
    keys.gpg("--quick-gen-key", "hidden", "ed25519", "sign", "29d")
    armored = keys.gpg("--armor", "--export", "in-armor")
    packet = b"\xfc\xff" + len(armored).to_bytes(4) + armored
    keyring = tmp_path / "keyring.gpg"
    keyring.write_bytes(packet + keys.gpg("--export", "hidden"))
    with pytest.raises(Reject, match="hidden: 20"):
        expiring([str(keyring)])


def test_a_key_that_cannot_sign_passes_though_it_expires(keys, tmp_path):
    keys.gpg("--quick-gen-key", "signs-nothing", "ed25519", "cert", "10d")
    expiring([export(keys, tmp_path, "signs-nothing")])


def test_primary_key_expiring_ends_its_subkeys_signing(keys, tmp_path):
    keys.gpg("--quick-gen-key", "cert-only", "ed25519", "cert", "10d")
    key = keys.fingerprint("cert-only")
    keys.gpg("--quick-add-key", key, "ed25519", "sign", "never")
    with pytest.raises(Reject, match="cert-only: 20"):
        expiring([export(keys, tmp_path, "cert-only")])


def test_signing_subkey_expiring_ends_its_signatures(keys, tmp_path):
    keys.gpg("--quick-gen-key", "subkey-signs", "ed25519", "sign,cert", "2y")
    key = keys.fingerprint("subkey-signs")
    keys.gpg("--quick-add-key", key, "ed25519", "sign", "10d")
    with pytest.raises(Reject, match="subkey-signs: 20"):
        expiring([export(keys, tmp_path, "subkey-signs")])


def test_expired_subkey_after_a_rotation_passes(keys, tmp_path):
    past = ["--faked-system-time", "20250101T000000"]
    keys.gpg(*past, "--quick-gen-key", "rotated", "ed25519", "cert", "never")
    key = keys.fingerprint("rotated")
    keys.gpg(*past, "--quick-add-key", key, "ed25519", "sign", "1d")
    keys.gpg("--quick-add-key", key, "ed25519", "sign", "never")
    expiring([export(keys, tmp_path, "rotated")])


def test_signer_whose_signing_keys_all_expired_is_named(keys, tmp_path):
    past = ["--faked-system-time", "20250101T000000"]
    keys.gpg(*past, "--quick-gen-key", "all-expired", "ed25519", "cert", "never")
    key = keys.fingerprint("all-expired")
    keys.gpg(*past, "--quick-add-key", key, "ed25519", "sign", "1d")
    with pytest.raises(Reject, match="all-expired: 2025"):
        expiring([export(keys, tmp_path, "all-expired")])


def test_keys_that_never_expire_pass(release_keyring, tmp_path):
    expiring([release_keyring])
