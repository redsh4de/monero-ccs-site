# Deploy and run

How to set up, upgrade and repair the two machines behind ccs.getmonero.org. The backend
runs ccs-back and its wallet. The web server renders and serves the site.

- An alert fired: [ALERTS.md](docs/ALERTS.md)
- You sign releases or addresses: [RELEASING.md](docs/RELEASING.md)
- How it works: [ARCHITECTURE.md](docs/ARCHITECTURE.md)

## Set up

You install both machines from your own computer, with `setup.sh`. Before you run it:

- Install Debian 13 on both machines.
- Let root log in over SSH with your key, and turn password logins off.
- Load your key into `ssh-agent`. `setup.sh` cannot ask for its passphrase.
- Connect to each machine once, and check its host key against your provider's console.
- If your computer needs another address, port or key to reach a machine, add an entry
  to your `~/.ssh/config`. Its `Host` must be the address that you give `setup.sh`. The
  backend always pushes to the web server's port 22.
- Allow SSH to both machines only from the operators' addresses. The web server must
  also accept the backend's address.

Do these as well:

- **Keep ccs-back's wallet files readable only by their owner.**
- Ask whoever runs getmonero.org's DNS for a CAA record. Then only the certificate
  authority you use can issue certificates for ccs.getmonero.org.
- Watch both machines' disks with your usual monitoring. A full or read-only disk stops
  the site's updates, but not the site.

### Check the release

**Check each release on your own computer before you install it.** Its scripts run as
root, and nothing on a new machine checks them first.

You need four files from the signers. `setup.sh` copies them to `/etc/ccs/` on both
machines:

- `release-signers.gpg`, from the release signers.
- `address-signers.gpg`, `addresses.txt` and `addresses.txt.asc`, from the address
  signer, who makes them as in [The address list](docs/RELEASING.md#the-address-list).

1. In a folder with the four files, show the keyrings' fingerprints, and check the address
   list's signature:

   ```sh
   gpg --no-armor --show-keys release-signers.gpg address-signers.gpg
   gpgv --keyring ./address-signers.gpg addresses.txt.asc addresses.txt
   ```

   Compare each fingerprint with the one its owner publishes, for example in
   `utils/gpg_keys/` of the monero repository. **Refuse a keyring that holds any other
   key, or on which `gpg` reports an error.** Whoever has that key could sign in a
   signer's place.

   Go on only if `gpgv` shows a good signature, with no warning about the key.
   **Otherwise the site shows no donation address.**

2. Download the release, and check its signatures and its archive:

   ```sh
   url=https://github.com/redsh4de/monero-ccs-site/releases/download/site-vN
   for f in ccs-site-vN.tar SHA256SUMS SHA256SUMS.asc; do
     curl -fsSLO "$url/$f"
   done
   gpgv --keyring ./release-signers.gpg SHA256SUMS.asc SHA256SUMS
   sha256sum --check SHA256SUMS
   ```

   Go on only if you see both:

   - good signatures from two release signers, with no warning of an expired or revoked
     key.
   - `ccs-site-vN.tar: OK`.

   `gpgv` cannot check the signature of a builder whose key you do not hold. That is
   fine.

3. Unpack it beside the four files:

   ```sh
   mkdir site-vN && tar -xf ccs-site-vN.tar -C site-vN
   ```

### Install

1. Put the certificate on the web server, in `/etc/ssl/ccs/` as `fullchain.pem` and
   `privkey.pem`. The first time, copy them from the current site, as ccs.getmonero.org
   still points there.
2. In the folder with the four files, run `setup.sh` and answer its questions:

   ```sh
   site-vN/deploy/setup.sh
   ```

   Nothing changes until you type `yes`. If `setup.sh` stops, fix what it names and run
   it again.

   `y` to Debian's security fixes installs them every day. A later `n` does not turn
   them off. For that, run `apt-get purge unattended-upgrades` on the machine.

   `setup.sh` keeps any of the four files that a machine already has. To replace one,
   see [Keys and certificates](#keys-and-certificates). It also installs
   `systemd-timesyncd` on a machine with no time service.

3. Choose one alert channel for both machines, as a fault on one often alerts on the
   other. It must take plain-text POSTs, as an ntfy topic or a chat bridge's webhook
   does. Services that want JSON, such as Slack's webhooks, do not work.

   Put its URL in the web server's `/etc/ccs/alert_url`. Keep the URL secret, as anyone
   who has it can post to the channel:

   ```sh
   printf '%s\n' 'https://ntfy.sh/<your topic>' >/etc/ccs/alert_url
   ```

### Switch over

Once both machines run the release:

1. Check that the web server serves the new site. The first page can take several
   minutes:

   ```sh
   curl -fsS --resolve 'ccs.getmonero.org:443:<web server's IP address>' \
     https://ccs.getmonero.org/status.json
   ```

   **Go on only when it prints the release.** If it does not, read
   `journalctl -u ccs-values -u ccs-push` on the backend, and
   `journalctl -u ccs-fetch -u ccs-update` on the web server.

2. Point ccs.getmonero.org at the web server.
3. When it serves the new site, put the same URL in the backend's `/etc/ccs/alert_url`.
   If you do this before the switch, the monitor alerts, as the old site has no
   `status.json`.
4. Send a test from each machine, and check that both arrive. The backend posts through
   Tor, which some webhook services refuse:

   ```sh
   # on the web server
   curl -fsS --data test "$(cat /etc/ccs/alert_url)"
   # on the backend
   curl -fsS -x socks5h://localhost/run/tor/socks --data test "$(cat /etc/ccs/alert_url)"
   ```

5. Optional: put a heartbeat URL in the backend's `/etc/ccs/heartbeat_url`. **Without
   it, nothing tells you when the monitor or Tor stops**, as the monitor's alerts leave
   through Tor too.

   Use a service that alerts when requests stop, such as healthchecks.io, with a period
   of 25 minutes and a grace of 30. The monitor requests the URL through Tor after each
   run that leaves no alert unsent. Check that the service shows the first request.

From then on, each install posts a line to the channel. If the line does not arrive, see
the causes in [ALERTS.md](docs/ALERTS.md#when-no-alert-arrives).

## Upgrade

[Check the new release](#check-the-release), then run its `setup.sh`, as in
[Install](#install). Only the signers tell you when there is one.

After a power loss or a `kill -9` during an install, install the new release or the one
before it again.

### Go back a release

After an upgrade, the release before it stays on disk. Install it on both machines within
10 minutes. After that, the monitor alerts that their releases differ:

```sh
/usr/local/lib/ccs/current/deploy/install.py web site-vN   # or backend
```

A machine installed or rebuilt since the last upgrade holds only the current release. On
it, run `rm /usr/local/lib/ccs/current`. Once the other machine has gone back, run the
older release's `setup.sh`.

### Debian packages

**Upgrade the packages that the render uses on both machines together.** Otherwise the
monitor finds pages that differ, and alerts. They are `python3-yaml`,
`python3-markdown-it`, `python3-mdit-py-plugins` and `python3-jinja2`.

Debian's daily security fixes can reach the two machines a day apart. The monitor may
alert until both have them.

## Repair and rebuild

The site keeps serving during most repairs. The machine rebuilds the state you delete.

### Repair the web server

After a crash, a fetch error about objects, or a page alert that stays:

```sh
systemctl stop ccs-fetch.path ccs-fetch.timer
rm -rf /var/lib/ccs/state/rendered
find /var/lib/ccs/fetch -mindepth 1 -delete
systemctl start ccs-fetch.service
systemctl start ccs-fetch.path ccs-fetch.timer
```

### Repair the monitor

On the backend:

```sh
systemctl stop ccs-monitor.timer
rm -rf /var/lib/private/ccs-monitor
systemctl start ccs-monitor.timer
```

### Replace a damaged release

If the release that the machine runs, N, is damaged, delete it. Delete the `rendered`
files too, or the damaged pages stay until the content changes. Then download and install
N again with the other release on disk, M:

```sh
rm -rf /usr/local/lib/ccs/releases/N /var/lib/ccs/state/rendered \
  /var/lib/private/ccs-monitor/rendered
/usr/local/lib/ccs/releases/M/deploy/install.py web site-vN   # or backend
```

With no other release on disk, run the `rm`, then `setup.sh` with release N, as in
[Install](#install).

### Rebuild a machine

Use the newest release that either machine runs.

To rebuild the web server:

1. Save `/etc/ccs/`, the certificate and `/var/lib/ccs/state/values`, which holds each
   proposal's pinned address. Nothing else on the machine matters.
2. On the new machine, restore `/etc/ccs/` and the certificate.
3. Run `setup.sh`, as in [Install](#install).
4. Put the saved `values` back, while no render runs, as one would overwrite them:

   ```sh
   systemctl stop ccs-update
   install -o ccs-update -g ccs-update -m 644 values /var/lib/ccs/state/
   ```

To rebuild the backend:

1. Save `/etc/ccs/`. **Back up ccs-back and its wallet too.** This guide does not cover
   them.
2. On the new machine, restore ccs-back first, as the install stops without its storage
   folder.
3. Restore `/etc/ccs/`, then run `setup.sh`, as in [Install](#install).

### After a compromise

Rebuild the machine, and replace every secret it held.

A compromised web server:

1. Take the web server offline.
2. Rebuild it, as in [Rebuild a machine](#rebuild-a-machine), with a `values` file saved
   before the compromise. Restore nothing from its old `/etc/ccs/`.
3. Replace the certificate.
4. Replace the alert URL in `/etc/ccs/alert_url` on both machines.
5. On the backend, delete the monitor's state, which read the web server's
   `status.json`: `rm -rf /var/lib/private/ccs-monitor`.

A compromised backend:

1. On the web server, revoke the push key:
   `truncate -s 0 /home/ccs-fetch/.ssh/authorized_keys`.
2. Rebuild it, as in [Rebuild a machine](#rebuild-a-machine). Restore nothing from its
   old `/etc/ccs/`, so the install makes a new push key.
3. Replace the alert URL in `/etc/ccs/alert_url` on both machines, and the heartbeat
   URL.

Until the backend is back, the site shows the last values. Each address it shows is on
the address list and pinned to its proposal.

## Keys and certificates

### New keyrings

**An expired address signer key closes every donation box on both machines.** An expired
release signer key stops installs. The monitor raises `key-expiry` 30 days before. The
signers extend and replace keys as in [Keys](docs/RELEASING.md#keys).

1. When the signers send a new keyring, check it with `gpg --no-armor --show-keys`, as in
   step 1 of [Check the release](#check-the-release).
2. Install it on both machines:

   ```sh
   install -m 0644 release-signers.gpg /etc/ccs/   # or address-signers.gpg
   ```

3. When the address signer replaced their key, install the list signed with the new key
   too, as in [A new address list](#a-new-address-list). Until then, every donation box
   is closed.

### A new address list

Installing a new list closes the donation boxes for up to a minute, while its two files
change. The web server uses the list from the next push.

1. On one machine, install both files:

   ```sh
   install -m 0644 addresses.txt addresses.txt.asc /etc/ccs/
   ```

2. Do the same on the other within 30 minutes. After that, the monitor alerts on pages
   that differ.

### SSH keys and addresses

Run `setup.sh` again, as in [Install](#install), when either machine's address or the
web server's host key changes, or when the push key leaks. For a leaked push key, first
run `rm /etc/ccs/push_key*` on the backend, so the install makes a new one.

Use the newest release that either machine runs, after you
[check it](#check-the-release).

### TLS certificate renewals

Renew the certificate with an ACME client, over port 80. nginx serves the challenges from
`/var/www/acme/.well-known/acme-challenge/`.

**Do not let the client edit the nginx site.** `install.py` replaces it on each upgrade.

1. Give the client `/var/www/acme` as its webroot.
2. Replace `/etc/ssl/ccs/` with a link to the folder where the client keeps the
   certificate.
3. Make the client run `systemctl reload nginx` after each renewal.
