# Deploy and run

Setup, upgrades and repairs for the two machines behind ccs.getmonero.org. The backend
runs ccs-back and its wallet. The web server renders and serves the site.

When an alert fires, see [ALERTS.md](docs/ALERTS.md). Signers follow
[RELEASING.md](docs/RELEASING.md), and [ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the
design.

---

## Set up

Check the release on your own computer. Then `setup.sh` installs both machines from
there, over SSH as root. Both machines must run Debian 13. Each machine must let you in
as root with your SSH key, never a password. Connect to each once yourself, and check
its host key against your provider's console: `setup.sh` trusts the keys your SSH holds.
For another port or key, give the machine's address its own entry in your
`~/.ssh/config`. The backend still pushes to the web server's port 22.

Watch both machines' disks with your usual monitoring. A full or read-only disk stops
the site's updates, but not the site.

Allow SSH to both machines only from the operators' addresses, and to the web server
also from the backend's, for the push. Ask whoever runs getmonero.org's DNS for a CAA
record. Then only the certificate authority you use can issue certificates for
ccs.getmonero.org.

### Check the release

Check the release once, on your own computer. Its scripts run as root, and nothing on a
new machine checks them first. Both machines also need four files in `/etc/ccs/`, which
`setup.sh` copies. The release signers give you `release-signers.gpg`.
The address signer gives you `address-signers.gpg`, `addresses.txt` and
`addresses.txt.asc`, made as in [The address list](docs/RELEASING.md#the-address-list).

1. In a folder with the four files, show the keyrings' fingerprints. Compare each with
   the one its owner publishes, for example in `utils/gpg_keys/` of the monero
   repository:

   ```sh
   gpg --show-keys release-signers.gpg address-signers.gpg
   ```

2. Download the release, and check its signatures and its archive. Expect good signatures
   from two release signers, with no warning of an expired or revoked key, then
   `ccs-site-vN.tar: OK`. A signature from a builder whose key you do not hold shows as
   one that gpgv cannot check, which is fine:

   ```sh
   url=https://github.com/redsh4de/monero-ccs-site/releases/download/site-vN
   for f in ccs-site-vN.tar SHA256SUMS SHA256SUMS.asc; do
     curl -fsSLO "$url/$f"
   done
   gpgv --keyring ./release-signers.gpg SHA256SUMS.asc SHA256SUMS
   sha256sum --check SHA256SUMS
   ```

3. Unpack it beside the four files:

   ```sh
   mkdir site-vN && tar -xf ccs-site-vN.tar -C site-vN
   ```

### Install

1. Put the certificate on the web server, in `/etc/ssl/ccs/` as `fullchain.pem` and
   `privkey.pem`. The first time, copy the current site's, since ccs.getmonero.org still
   points at the old site.
2. In the folder with the four files, run `setup.sh`, and answer its questions:

   ```sh
   site-vN/deploy/setup.sh
   ```

   It asks for the web server's address, the backend's IP address and ccs-back's storage
   folder. Then it asks whether Debian installs its security fixes each day, and whether
   each machine installs new releases by itself, as in [Upgrade](#upgrade). Both default
   to no. It shows the release each machine runs, and goes on once you type `yes`.
   It copies the release and the four files to both machines. It never replaces a file
   that is already in `/etc/ccs/`: for that, see
   [Keys and certificates](#keys-and-certificates). It installs `systemd-timesyncd`
   where no time service is installed, as the web server refuses values stamped over 5
   minutes ahead. It gives the backend the web server's host key, as your own SSH reads
   it. Then it installs both machines. When it stops, it names the section of this file
   that fixes the problem. Each step is safe to repeat, so run it again once you have
   fixed it.

3. Put the alert channel's URL in the web server's `/etc/ccs/alert_url`. Use one channel
   for both machines: a fault on one often alerts on the other.

   Each alert goes to that URL as a plain-text POST. So use a service that takes one,
   such as an ntfy topic, or a chat bridge's webhook. A service that wants JSON, such as
   Slack's webhooks, does not work. Anyone with the URL can post to the channel, so keep
   it secret:

   ```sh
   printf '%s\n' 'https://ntfy.sh/<your topic>' >/etc/ccs/alert_url
   ```

**Keep ccs-back's wallet files readable only by their owner.**

### Switch over

Once both machines run the release:

1. Point ccs.getmonero.org at the web server.
2. When it serves the new site, test the alert channel from the backend, through Tor.
   Some webhook services refuse Tor:

   ```sh
   curl -fsS -x socks5h://localhost/run/tor/socks --data test '<alert URL>'
   ```

3. Put the same URL in the backend's `/etc/ccs/alert_url`. Leave it empty until now: the
   monitor finds no `status.json` on the old site, so it would alert.
4. Optional: put a heartbeat URL in the backend's `/etc/ccs/heartbeat_url`. The monitor
   requests it through Tor when a run ends with no alert left unsent. Use a service that
   alerts when the requests stop, such as healthchecks.io, with a period of 25 minutes
   and a grace of 30. **Without it, nothing tells you when the monitor or Tor stops**:
   the monitor's alerts leave through Tor too.

From then on, each install posts a line to the channel. A channel that stops working
shows at the next install.

---

## Upgrade

To upgrade, run `setup.sh` with the new release, as in [Install](#install). It upgrades
the web server first, as a site older than the backend raises `old-release`. Nothing
tells you of a new release but its signers.

Or answer `y` to `setup.sh`'s upgrade question, and each machine installs the next
release by itself. Every hour, `ccs-upgrade.timer` fetches the next release's
`SHA256SUMS` as `nobody`, the backend through Tor. Once 24 checks on the web server find
the same file, or 48 on the backend, `install.py` installs it. A failed check counts for
nothing, and a changed file starts the count again. So the web server goes first, unless
its checks fail for a day.

A failed automatic upgrade posts `ccs upgrade: site-vN failed to install` once, and
tries again each hour. Once its switch has failed and gone back, it stops trying those
files, and looks for no later release. Read `journalctl -u ccs-upgrade`, then run
`setup.sh` with a fixed release.

`/etc/ccs/hold` keeps a machine on its release. `setup.sh` asks at each run: `n`, the
default, creates the file on both machines, and `y` deletes it. To go back, create it on
both machines, then use the opposite order: the backend first. The previous release
stays on disk, so going back one release needs no download. On each machine, run this
with its name:

```sh
/usr/local/lib/ccs/current/deploy/install.py backend site-vN   # then web
```

For automatic upgrades, delete `/etc/ccs/hold` once you have installed a fixed release.

After a power loss or a `kill -9` during an install, install either release again.

**Upgrade the render's Debian packages on both machines together.** Otherwise the
monitor finds pages that differ. These are `python3-yaml`, `python3-markdown-it`,
`python3-mdit-py-plugins` and `python3-jinja2`. Daily security fixes can reach the two
machines a day apart, so the monitor may alert until both have them.

---

## Repair and rebuild

Most repairs delete state that the machine rebuilds, while the site keeps serving.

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

Delete it, and install it again with the other release on disk, M, which downloads and
checks it:

```sh
rm -rf /usr/local/lib/ccs/releases/N
/usr/local/lib/ccs/releases/M/deploy/install.py web site-vN   # or backend
```

With no other release on disk, run `setup.sh` again with release N, as in
[Install](#install).

### Rebuild a machine

**To rebuild the web server, save `/etc/ccs/`, the certificate and
`/var/lib/ccs/state/values`.** That file holds each proposal's pinned address. Nothing
else on the machine matters.

1. Restore `/etc/ccs/` and the certificate. Run `setup.sh` again, as in
   [Install](#install), with the newest release either machine runs.
2. Put the saved `values` back:
   `install -o ccs-update -g ccs-update -m 644 values /var/lib/ccs/state/`.

**To rebuild the backend, you need only its `/etc/ccs/`.**

Restore its `/etc/ccs/`, then run `setup.sh` again, as in [Install](#install), with the
newest release either machine runs.

### After a compromise

Rebuild a compromised machine, and replace the secrets it held.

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
2. Replace the alert URL in `/etc/ccs/alert_url` on both machines, and the heartbeat URL.
3. Rebuild it, as in [Rebuild a machine](#rebuild-a-machine). Restore nothing from its
   old `/etc/ccs/`, so the install makes a new push key.

The site keeps the last values meanwhile. All their addresses are on the list, and each
stays pinned to its proposal.

---

## Keys and certificates

### New keyrings

**An expired address signer key closes every donation box on both machines.** An expired
release signer key stops installs, and the monitor raises `release`. Signers extend and
replace keys as in [Keys](docs/RELEASING.md#keys).

When the signers send a new keyring, install it on both machines:

```sh
install -m 0644 release-signers.gpg /etc/ccs/   # or address-signers.gpg
```

### A new address list

**A new address list closes the donation boxes for up to a minute, while its two files
change.** The web server uses it at the next push.

1. On one machine, run `install -m 0644 addresses.txt addresses.txt.asc /etc/ccs/`.
2. Within 10 minutes, do the same on the other. Otherwise the monitor finds pages that
   differ.

### SSH keys and addresses

When the push key leaks, the backend's address changes, or the web server's host key
changes, run `setup.sh` again, as in [Install](#install). Use the newest release either
machine runs, checked as in [Check the release](#check-the-release). For a new push key,
first run `rm /etc/ccs/push_key*` on the backend.

### TLS certificate renewals

Renew the certificate with an ACME client, through port 80. Port 80 serves
`/var/www/acme` at `/.well-known/acme-challenge/`.

1. Give the ACME client `/var/www/acme` as its webroot.
2. Replace `/etc/ssl/ccs/` with a link to the certificate folder it keeps.
3. Make the client run `systemctl reload nginx` after each renewal.

**Do not let the ACME client edit the nginx site.** `install.py` replaces it on each
upgrade.
