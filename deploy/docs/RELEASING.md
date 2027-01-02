# Releases and signing

Two maintainers build each release on x86_64 Linux, and both sign it. Each signs from a
separate signing account, set up as in [Maintainer setup](#maintainer-setup).
[ARCHITECTURE.md](ARCHITECTURE.md#the-release-from-tag-to-install) explains the build
and the install.

## Maintainer setup

**Keep development and signing apart.** Every pnpm command and editor extension runs
dependency code with your account's rights.

### Development account

- Use pnpm 11.4 or later, and only pnpm. Never run `npm install`, `npx` or `yarn` here.
- Keep your account out of the `docker` and `libvirt` groups. Either gives root to any
  code it runs.
- Read a change to `package.json`, `pnpm-workspace.yaml`, `pnpm-lock.yaml`,
  `astro.config.mjs` or `.vscode/` as code that runs on your machine.
- Run an outside contributor's branch only in a container or a throwaway virtual
  machine.
- Update dependencies in their own pull request. Never allow a package's build scripts
  just to silence a warning.
- Put no token in a remote URL. Every package you run can read it.

### Signing account

- Sign on a second machine, or as a second user who logs in on their own console. Never
  switch to that user from your desktop's terminal.
- Give that account rootless Podman, GNU `tar`, `git` 2.41 or later, `curl`, `gpg`,
  `less` and Python 3.12 or later. Its OpenSSL must be 3.2 or later, whose Keccak checks
  an address. Give it no Node, pnpm, editor or AI agent.
- Clone over HTTPS without credentials. The signing account holds no GitHub token and no
  browser session.
- Put `release-signers.gpg` in its home, built from fingerprints you checked yourself.

### Your key

- Keep the primary key offline, with an expiry, and the signing subkey on a hardware
  token.
- Turn on the token's touch policy, for example `ykman openpgp keys set-touch sig on`. A
  YubiKey signs without a touch by default.
- Unplug the token when you are not signing.

### GitHub

- Sign in with a passkey or a security key.
- Protect `main` and the `site-v*` tags with rulesets. A change to `main` needs the
  other maintainer's approval, admins included.
- Make any token fine-grained, for this repository only, with a short expiry.

## Build and sign

Each release signer builds the same tag, reads every change, and attests it. A release
goes out once two release signers have attested the same bytes.

```
  +---------------+      +---------------+      +---------------+      +---------------+
  |  First signer |      | Second signer |      |     GitHub    |      |   Operators   |
  |   builds and  |----->| builds again, |----->|  the release, |----->|   install it  |
  |    attests    |      |    attests    |      |  2 signatures |      |               |
  +---------------+      +---------------+      +---------------+      +---------------+
```

### Each release signer

**The second signer starts at step 2 once the first signer's attestation is on `main`.**
Until then, `release.py` cannot see it, and says the release needs two attestations.

1. The first signer tags the commit in their development account, and pushes the tag:

   ```sh
   git tag site-vN
   git push origin site-vN
   ```

2. In the signing account, fetch the tag, the tag before it and the attestations so far.
   `release.py` compares the lockfile with the one before. Do not check out `site-vN`,
   except for release 1: its scripts run only after two signers have read them.

   ```sh
   git fetch origin main tag site-vN tag site-vK  # K is N-1; for release 1, leave it out
   ```

3. Choose the release whose scripts you run:

   - If you signed a release before, stay on the last one you signed, `site-vM`. You
     read its scripts in its review. They check release N-1, and run its scripts if
     those differ.
   - If you never signed one, check out `site-vK`, and read its scripts whole.
   - For release 1, check out `site-v1` itself, and read its scripts whole.

   To read the scripts whole:

   ```sh
   scripts="deploy/signer/release.py deploy/shared/modules.py deploy/shared/config.py
     deploy/shared/gittree.py deploy/shared/lib.py deploy/checks/addresses.py
     deploy/checks/build.py deploy/checks/common.py deploy/checks/keys.py
     deploy/checks/lockfile.py deploy/checks/markup.py deploy/checks/release.py
     deploy/checks/style.py"
   cat -v $scripts | less
   ```

4. Build, with your name for your attestation's folder:
   `deploy/signer/release.py site-vN <your name>`. If it says your build differs from
   another release signer's, do not sign, and tell them.
5. Read every change it shows, as in [Read the changes](#read-the-changes). Answer `y`
   only if you expect each change. If you refuse the tag, [replace it](#replace-a-tag).
6. Copy `release-site-vN/` to your development account, and add your attestation to the
   repository in a pull request:

   ```sh
   cp -r release-site-vN/attestations .
   git add attestations/site-vN/<your name>
   ```

7. When `release.py` says to create the GitHub release, two release signers have
   attested. Publish it from your development account, and tell the operators. Every
   install checks the signatures, so that account needs no trust:

   ```sh
   cd release-site-vN
   gh release create site-vN ccs-site-vN.tar SHA256SUMS SHA256SUMS.asc --notes ""
   ```

   If something is wrong with it, [stop it](#stop-a-release).

   When the render needs a new package, ask the operators to run `setup.sh` the same
   day. The monitor alerts until both machines have it.

   A release must read what the one before it left in `/var/lib/ccs/`, as an install
   renders before it fetches.

### Read the changes

**Refuse any change you do not expect.** `release.py` shows every change since release
N-1: the lockfile, against tag N-1 in your clone, and `deploy/` line by line, then
`dist/` word by word. Release 1 compares with nothing, so it shows each of them whole.

When the site really links to a new host, add it to `deploy/checks/site-hosts`. When its
CSS uses a new property, function or at-rule, add that to `deploy/checks/site-css`.
Either change shows in the review.

**A font or image shows only as `Bin`, and either can show a wrong address.** Each one
is a file of the tag, so it changes only when that file did. Look at each one that
changed, in your development account.

### Replace a tag

A tag that a signer refuses is never published. Fix the problem on `main`, and use the
same number again, as release N+1 cannot be built without release N.

1. Lift the ruleset on the `site-v*` tags.
2. In the first signer's development account, delete the tag:

   ```sh
   git push origin :site-vN
   git tag -d site-vN
   ```

3. If `attestations/site-vN/` is on `main`, delete it in a pull request.
4. Tag the fixed commit `site-vN`, push the tag, and put the ruleset back.
5. In each signing account, run `git tag -d site-vN`, and move `release-site-vN/` away.
   Then start again at step 2 of [Each release signer](#each-release-signer).

### Stop a release

1. Delete the release on GitHub. Keep its three files, as the next build compares with
   them.
2. Tell the operators. A machine that installed it goes back, as in
   [Go back a release](../README.md#go-back-a-release).
3. Put the three files in `<folder>/download/site-vN/`, and build the next release with
   `RELEASES=file://<folder>`.
4. Ask the operators to run `setup.sh` with the next release.

### Change the release scripts

**A change to the scripts takes effect one release later.** Release N-1's scripts build
release N. So a new pnpm pin goes into `release.py` one release before the new
`packageManager` goes into `package.json`.

## Attestations

Anyone can rebuild a release, and attest that they got the same bytes. The build is
reproducible, so every builder's `SHA256SUMS` matches byte for byte. An install counts
only the release signers' keys, but every attestation is public evidence of the build.

To attest, follow steps 2 to 6 of [Each release signer](#each-release-signer), with your
own key, in an account set up as in [Signing account](#signing-account). Your key needs
no place in `release-signers.gpg`.

Each attestation is a folder, `attestations/site-vN/<builder>/`, holding the builder's
`SHA256SUMS` and their signature over it, `SHA256SUMS.asc`. To see who built release N,
with keys you trust, run:

```sh
for dir in attestations/site-vN/*/; do
  gpgv --status-fd 1 --keyring <keys you trust> "$dir/SHA256SUMS.asc" \
    "$dir/SHA256SUMS" 2>/dev/null |
    awk '$2 == "BADSIG" { b = 1 } $2 == "GOODSIG" { g = 1; $1 = $2 = $3 = ""; print }
      END { exit !g || b }' &&
    cat "$dir/SHA256SUMS"
done
```

Each signer's name should come before the same line. The loop counts signatures as an
install does, from gpgv's status lines. A good one from a current key counts, a bad one
rejects the folder, and one from a key you lack is skipped. gpgv's exit status is no
guide: 0 for an expired or revoked key's signature, and not 0 when a key you lack also
signed.

## The address list

A Core Team member, the address signer, makes the list once for each wallet.

1. Make a view-only wallet from the published CCS address and view key.
2. Write its first N subaddresses of account 0 to `subaddresses.txt`, one on each line.
   Pick N well above the count ccs-back has given out.
3. Install the QR tools: `apt install qrencode python3-zbar`. Python's OpenSSL must be
   3.2 or later, whose Keccak checks each address.
4. Make the list from a release's `deploy/` folder, with the General Fund address from
   getmonero.org. It reads each QR code back before it writes the code:

   ```sh
   deploy/signer/address-list.py subaddresses.txt <General Fund address> >addresses.txt
   ```

   If the list replaces another, compare them with `diff`. A longer list only adds lines.

5. Sign the list: `gpg --detach-sign --armor addresses.txt`.
6. Give `addresses.txt` and `addresses.txt.asc` to the operators of both machines. The
   first time, also give them your public key:
   `gpg --export <fingerprint> >address-signers.gpg`.
7. Publish the sha256 of `addresses.txt` in a Monero meta issue.

Anyone with the view key can make the same subaddresses and compare. When the
`list-end` alert fires, make a longer list the same way. The `addresses` alert means that
ccs-back already gave out an address beyond the list.

## Keys

### Extend a signer key

**Once a signer key expires, the deploy counts none of its signatures, old ones
included.** The monitor checks both keyrings, and its `key-expiry` alert fires 30 days
before. Then:

1. On the machine with the primary key, the owner extends the key and its subkeys:

   ```sh
   gpg --quick-set-expire <fingerprint> 2y
   gpg --quick-set-expire <fingerprint> 2y '*'
   ```

2. The owner sends the extended key, `gpg --export <fingerprint>`, to the other signers.
   They also import it with `gpg --import` in the account they sign from. Until then, gpg
   there refuses to sign after the old expiry.
3. One signer rebuilds the keyring that holds it from its signers' current keys:
   `gpg --export <fingerprint>... >release-signers.gpg`, or `address-signers.gpg`.
4. Each signer checks the new keyring as in step 1 of
   [Check the release](../README.md#check-the-release), and puts it in their signing
   account. Operators follow [New keyrings](../README.md#new-keyrings).

The second command skips subkeys that already expired, so extend the key in time.
Extending keeps old signatures good, so nothing needs signing again.

### Replace the address signer's key

The address signer signs `addresses.txt` again with the new key. They send the new
`addresses.txt.asc` and `address-signers.gpg` to the operators together.

### Remove or replace a release signer

When a release signer leaves or replaces their key, the current signers sign each
installed release again. **Until then, rebuilds and `release.py` refuse those
releases.**

1. Each of the two current signers checks each release that a machine runs against the old
   `release-signers.gpg`, as in [Check the release](../README.md#check-the-release).
2. Update `release-signers.gpg` on both machines, and in each signing account.
3. Each of the two signs each `SHA256SUMS` they checked, and no other copy:
   `gpg --detach-sign --armor -o <name>.asc SHA256SUMS`.
4. Join the two signatures, and replace the published ones:

   ```sh
   cat first.asc second.asc >SHA256SUMS.asc
   gh release upload site-vN SHA256SUMS.asc --clobber
   ```
