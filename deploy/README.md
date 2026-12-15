# Deploy and run

Setup, upgrades and repairs for the two machines behind ccs.getmonero.org. The backend
runs ccs-back and its wallet. The web server renders and serves the site.

When an alert fires, see [ALERTS.md](docs/ALERTS.md). Signers follow
[RELEASING.md](docs/RELEASING.md), and [ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the
design.

---

## Set up

Set up the backend first: its install prints the command for the web server.

```
.. BACKEND .....................                      .. WEB SERVER ..................
:                              :                      :                              :
: +--------------------------+ :     the command      : +--------------------------+ :
: |  1. install.py backend   |------------------------->|    2. install.py web     | :
: +--------------------------+ :                      : +--------------------------+ :
:                              :                      :                              :
: +--------------------------+ :   its fingerprint    : +--------------------------+ :
: |    4. compare the two    |<-------------------------|    3. ssh-keygen -lf     | :
: +--------------------------+ :                      : +--------------------------+ :
:                              :                      :                              :
................................                      ................................
```

Watch both machines' disks with your usual monitoring. A full or read-only disk stops
the site's updates, but not the site.

Allow SSH to both machines only from the operators' addresses, and to the web server
also from the backend's, for the push. Ask whoever runs getmonero.org's DNS for a CAA
record. Then only the certificate authority you use can issue certificates for
ccs.getmonero.org.

### Check the release

Check the release once, on your own computer, and copy it to both machines. Its
`install.py` runs as root, and nothing on a new machine checks it first. Both machines
also need four files in `/etc/ccs/`. The release signers give you `release-signers.gpg`.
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

3. Copy the four files and the release to both machines. The web server refuses values
   that the backend stamped over 5 minutes ahead, so `systemd-timesyncd` keeps the clocks
   right:

   ```sh
   for host in <backend address> <web server address>; do
     ssh "root@$host" 'apt install -y systemd-timesyncd && install -d /etc/ccs site-vN'
     scp release-signers.gpg address-signers.gpg addresses.txt addresses.txt.asc \
       "root@$host:/etc/ccs/"
     ssh "root@$host" tar -xf - -C site-vN <ccs-site-vN.tar
   done
   ```

### The backend

Run these steps as root on the backend, in `site-vN/`.

1. Install, with the web server's address and ccs-back's storage folder, usually
   `/var/www/ccs-back/storage/app`:

   ```sh
   deploy/install.py backend site-vN <web server address> <ccs-back folder>
   ```

2. Compare the host key fingerprint that the install printed with
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the web server.

**Keep ccs-back's wallet files readable only by their owner.**

### The web server

Run these steps as root on the web server, in `site-vN/`.

1. Put the certificate in `/etc/ssl/ccs/`, as `fullchain.pem` and `privkey.pem`. The
   first time, copy the current site's, since ccs.getmonero.org still points at the old
   site.
2. Run the command that the backend's install printed, with the backend's IP address. It
   checks the nginx site and restarts nginx in its sandbox:

   ```sh
   deploy/install.py web site-vN <backend IP address> '<push key>'
   ```

3. Put the alert channel's URL in `/etc/ccs/alert_url`. Use one channel for both
   machines: a fault on one often alerts on the other.

   Each alert goes to that URL as a plain-text POST. So use a service that takes one,
   such as an ntfy topic, or a chat bridge's webhook. A service that wants JSON, such as
   Slack's webhooks, does not work. Anyone with the URL can post to the channel, so keep
   it secret:

   ```sh
   printf '%s\n' 'https://ntfy.sh/<your topic>' >/etc/ccs/alert_url
   ```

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

Each machine installs the next release by itself. Every hour, `ccs-upgrade.timer`
fetches the next release's `SHA256SUMS` as `nobody`, the backend through Tor. Once 24
checks on the web server find the same file, or 48 on the backend, `install.py` installs
it. A failed check counts for nothing, and a changed file starts the count again. So the
web server goes first, unless its checks fail for a day. A site older than the backend
raises `old-release`.

A failed upgrade posts `ccs upgrade: site-vN failed to install` once, and tries again
each hour. Once its switch has failed and gone back, it stops trying those files, and
looks for no later release. Read `journalctl -u ccs-upgrade`, then install the release
by hand:

```sh
/usr/local/lib/ccs/current/deploy/install.py web site-vN   # or backend
```

To keep a machine on its release, create `/etc/ccs/hold`. To go back, create it on both
machines, then use the opposite order: the backend first. The previous release stays on
disk, so going back one release needs no download. Run the same command with its name.
Delete `/etc/ccs/hold` once you have installed a fixed release.

After a power loss or a `kill -9` during an install, install either release again.

**Upgrade the render's Debian packages on both machines together.** Otherwise the
monitor finds pages that differ. These are `python3-yaml`, `python3-markdown-it`,
`python3-mdit-py-plugins` and `python3-jinja2`.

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

With no other release on disk, use release N's own `install.py`, copied as in
[Check the release](#check-the-release).

### Rebuild a machine

**To rebuild the web server, save `/etc/ccs/`, the certificate and
`/var/lib/ccs/state/values`.** That file holds each proposal's pinned address. Nothing
else on the machine matters.

1. Copy the release to it, as in [Check the release](#check-the-release), and restore
   `/etc/ccs/`.
2. Install it, as in [The web server](#the-web-server). The push key is in the backend's
   `/etc/ccs/push_key.pub`.
3. Put the saved `values` back:
   `install -o ccs-update -g ccs-update -m 644 values /var/lib/ccs/state/`.
4. On the backend, read the new host key, as in
   [SSH keys and addresses](#ssh-keys-and-addresses).

**To rebuild the backend, you need only its `/etc/ccs/`.**

1. Copy the release to it, as in [Check the release](#check-the-release), and restore
   `/etc/ccs/`.
2. Install it, as in [The backend](#the-backend).
3. On the web server, run the command that `install.py backend` prints.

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
changes:

1. On the backend, delete what changed: `rm /etc/ccs/push_key*` for a new push key, or
   `rm /etc/ccs/known_hosts` for a new host key.
2. Run `/usr/local/lib/ccs/current/deploy/install.py backend site-vN`, with the
   installed release.
3. Compare the host key fingerprint that it prints with
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the web server.
4. For a new push key or address, run the command that it prints on the web server, with
   the backend's IP address.

### TLS certificate renewals

Renew the certificate with an ACME client, through port 80. Port 80 serves
`/var/www/acme` at `/.well-known/acme-challenge/`.

1. Give the ACME client `/var/www/acme` as its webroot.
2. Replace `/etc/ssl/ccs/` with a link to the certificate folder it keeps.
3. Make the client run `systemctl reload nginx` after each renewal.

**Do not let the ACME client edit the nginx site.** `install.py` replaces it on each
upgrade.
