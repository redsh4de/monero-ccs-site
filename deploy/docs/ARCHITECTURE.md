# Architecture

To run the deploy, see [README.md](../README.md). [THREAT-MODEL.md](THREAT-MODEL.md) covers
the threats and the input checks.

---

## Parts and data flow

Data flows one way, from the backend to the web server, and the monitor checks the
result.

```
.. BACKEND .............................................................
:                                                                      :
: +------------+    +------------+                      +------------+ :
: |  ccs-back  |--->| values.py  |                      | monitor.py | :
: +------------+    +------------+                      +------------+ :
:                          |                                   ^       :
...........................|...................................|........
                           |  SSH push: the values             |  Tor: the pages
                           |                                   |
.. WEB SERVER .............|...................................|........
:                          v                                   |       :
:                   +------------+    +------------+    +------------+ :  +------------+
:                   |  fetch.py  |--->| update.py  |--->|   nginx    |--->|  visitors  |
:                   +------------+    +------------+    +------------+ :  +------------+
:                          ^                                           :
...........................|............................................
                           |  HTTPS, on a change or hourly
                           |
                    +------------+
                    |   GitLab   |
                    +------------+
```

1. `values.py` reads ccs-back's JSON about once a minute, and writes the values: each
   proposal's amount raised, contribution count and donation address. The push sends
   them to the web server over SSH.
2. Each push starts `fetch.py`. It calls GitLab when the push's `gitlab` line differs
   from the one last fetched, or once an hour.
3. `update.py` runs after each fetch, and checks the values and the address list. When
   something changed, it renders the site with [the render](../render/README.md). It
   switches to the new site only once `guards/site.py` accepts it.
4. nginx serves the site.
5. The monitor renders the site again, and compares it with the live site over Tor, byte
   for byte.

Astro builds the design as templates, and the render fills them on the web server. Node
runs on neither machine.

### The values

`values.py` writes one line for each proposal, then two closing lines:

```
proposal example-funding raised=10 contributions=3 address=888tNk…
proposal Core%20website%20translation raised=0 contributions=0 address=-
gitlab sha256=1c0e…
updated 1762600000
```

- `proposal`: one proposal, named as in its page's URL. It holds the amount raised, the
  number of contributions and the donation address, or `-` for none.
- `gitlab`: a hash of ccs-back's proposals commit and of its Ideas stage, which lists
  the open merge requests.
- `updated`: when `values.py` wrote the file, in Unix time. The web server refuses a file
  that is not newer than the last, or that is over 5 minutes ahead.

### Pins

The web server pins each donation address to the first proposal that shows it:

- No other proposal can show a pinned address.
- A pinned proposal cannot change to a listed address it is not pinned to.

`guards/values.py` refuses a push that breaks a pin. The site then keeps its last good
values.

A pin counts only while the signed list holds its address. A list for a new wallet does
not hold the old addresses, so their pins stop counting.

The pins are lines at the end of `/var/lib/ccs/state/values`, such as
`pin example-funding 888tNk…`.

### The address list

The address signer signs one line for each address, with its QR code:

```
888tNk… /i5PG/wVDUa…
general-fund 888tNk… /i5PG/wVDUa…
```

The code is the QR code's modules, one bit each, dark as 1, row by row, in base64.
`address-list.py` makes each code with qrencode and reads it back with zbar before the
signer signs. The servers draw the PNG from these bits, so neither runs a QR encoder or
decoder.

### Files

The folders in `deploy/` follow the machine that runs their files:

| Folder           | Holds                                                                         | Runs on                                   |
| :--------------- | :---------------------------------------------------------------------------- | :---------------------------------------- |
| `deploy/` itself | `install.py`, `setup.sh`, the settings, the README and the shared scripts     | Both servers; `setup.sh` on your computer |
| `web/`           | `fetch.py`, `update.py`, their units and nginx's settings                     | The web server                            |
| `backend/`       | `values.py`, `monitor.py` and their units                                     | The backend                               |
| `signer/`        | `release.py` and `address-list.py`                                            | The signers' machines                     |
| `render/`        | `render.py`, `status.py` and their modules                                    | Both servers                              |
| `guards/`        | The deploy's checks, one module for each input                                | Both servers and the signers' machines    |
| `docs/`          | How the site works, why it is safe, how to release, and what each alert means | Read by people; each release ships them   |

Each script that imports the deploy's modules loads them through `modules.py`, from their
own source, so a planted folder or a cached `.pyc` never runs. `modules.py` loads
`safety.py` and `qr.py` from `render/`. `render.py` and `status.py` instead import their
modules from `render/` through the import path, and `mrs.py` imports only Python's own.

Both servers keep the installed releases in `/usr/local/lib/ccs/releases/`. The link
`/usr/local/lib/ccs/current` names the one in use.

The web server keeps its data in `/var/lib/ccs/`:

| Path      | Holds                                                                         | Written by           |
| :-------- | :---------------------------------------------------------------------------- | :------------------- |
| `in/`     | The pushed `values`, and the links `repo` and `mr` to the fetched content     | The push, `fetch.py` |
| `fetch/`  | The proposals repository, its exported trees, and the merge request sets      | `fetch.py`           |
| `state/`  | The `values` applied last, with the pins, and the hash of the inputs rendered | `update.py`          |
| `work/`   | One run's input and output, made afresh each run                              | `update.py`          |
| `site/`   | The site that nginx serves, and the one before it                             | `update.py`          |
| `current` | A link to the site in `site/` that nginx serves                               | `update.py`          |

So `/var/lib/ccs/current` is the served site, and `/usr/local/lib/ccs/current` is the
installed release.

The backend keeps the values it pushes in `/var/lib/ccs-backend/values`. The monitor
keeps its state in `/var/lib/private/ccs-monitor/`.

---

## The release, from tag to install

Two maintainers build the same release from one tag, and a machine installs it only with
both signatures.

A release is three files on the GitHub release `site-vN`:

- `ccs-site-vN.tar`: `deploy/` and the built site in `dist/`, with its templates.
- `SHA256SUMS`: the archive's hash, as `sha256sum` writes it. The version is in the
  signed file name, so an older release cannot pass as a newer one.
- `SHA256SUMS.asc`: the release signers' signatures over `SHA256SUMS`.

Every builder's signature also goes into `attestations/site-vN/<builder>/`, as Bitcoin
Core keeps them in `guix.sigs`. Anyone can attest. A machine counts only good signatures
from the keys in `release-signers.gpg`, and skips any other.

`release.py` packs the same bytes on any machine, so every builder signs one build. It:

- runs the scripts of release N-1, which two signers read, so a new script never runs
  before its review;
- builds in a StageX Node image pinned by digest, with a pinned pnpm;
- fetches packages with only the lockfile in reach, once `guards/lockfile.py` finds that
  each comes from the registry by name and version;
- installs them without their build scripts and builds, both with no network;
- takes `deploy/` from the tag, so the build cannot change the scripts it ships;
- checks release N-1 before it shows the changes since then;
- refuses a build that holds what a release may not, as `guards/build.py` lists;
- stops when the build differs from a release signer's attestation.

`install.py` switches a machine to a release only after it checks it. It:

- refuses a release older than the installed one, unless that release is still on disk;
- installs the Debian packages in `deploy/packages` and `deploy/<role>/packages`;
- unpacks the release into `/usr/local/lib/ccs/releases/N`, and points
  `/usr/local/lib/ccs/current` at it;
- starts the release's paths and timers, and removes the units only the old one had;
- on the web server, renders with the new release and lets nginx check the new site
  first;
- goes back to the old release and its settings when any part of the switch fails or is
  stopped by INT, TERM or QUIT;
- logs the switch and any undo to `/var/log/ccs-install.log`, and goes on after a
  dropped SSH session.

The units run from `current`, so scripts, render and design change together.

**An automatic upgrade runs the old release's `install.py`; `setup.sh` runs the new
one's.** So a change to `install.py` reaches automatic upgrades one release late. A
release must keep every path and unit name that the old `install.py` reads.

---

## Units and timing

Two path units and three timers start all the work.

| Unit                 | Starts when                                        | Runs                                             |
| -------------------- | -------------------------------------------------- | ------------------------------------------------ |
| `ccs-values.path`    | ccs-back rewrites `proposals.json`                 | `values.py`, then the push in `ccs-push.service` |
| `ccs-fetch.path`     | A push lands in `/var/lib/ccs/in/values`           | `fetch.py`                                       |
| `ccs-fetch.timer`    | Every hour, after a random wait of up to 5 minutes | `fetch.py`, for when the backend is silent       |
| `ccs-update.service` | After every fetch, whatever its result             | `update.py`                                      |
| `ccs-monitor.timer`  | Every 15 to 25 minutes                             | `monitor.py`                                     |
| `ccs-upgrade.timer`  | Every hour, counted from boot                      | `upgrade.py`, which runs `install.py`            |

Every `ccs-*` service runs in the sandbox of `sandbox.conf`, except `ccs-upgrade`, which
runs `install.py` as root. The sandbox takes away every privilege, device and namespace,
and limits the system calls. Each unit opens only the sockets it needs, and the monitor
only Tor's.

nginx, which serves every visitor, gets a sandbox of its own,
`web/nginx-sandbox.conf`:

- it keeps only the rights to bind ports 80 and 443, drop to www-data, and open its
  logs;
- it writes only its logs and temporary files;
- it sees its own folder as `/run`, so it cannot reach systemd.

---

## What the monitor checks

Each run, the monitor rebuilds the site from the backend's own sources: the values from
ccs-back's latest file, and the pages rendered again when an input changed. It compares
them with the live site, byte for byte.
[ALERTS.md](ALERTS.md#monitor-alerts) lists its checks in order, each with its alert.

Each run compares the main pages, the feed, each page with a donation box, and each QR
code. It also compares the next 10 files of the site in turn, and every page that failed
before. So a change to a file compared only in turn shows within one rotation: at a run
every 20 minutes or so, about 700 files a day.
