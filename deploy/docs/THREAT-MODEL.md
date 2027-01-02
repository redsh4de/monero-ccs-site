# Threat model

**Some attacks can change what visitors see, with no alert:** see
[Not detected](#not-detected). The worst are a `markdown-it-py` bug, and a web server
that singles out visitors.

## What checks each input

`checks/` makes every decision to accept or refuse pushed or signed bytes. It reads each
input once, with a size cap, decides on those bytes, and refuses anything unexpected. A
release's archive is the exception: it is read twice, from a folder only root or the
signer can write, and only `release.py` caps its size, as it downloads.

| Input                                    | From                              | Arrives by                           | Checked by                       | Lands in                       |
| ---------------------------------------- | --------------------------------- | ------------------------------------ | -------------------------------- | ------------------------------ |
| Values                                   | ccs-back, on the backend          | `collect.py`, then the SSH push      | `checks/values.py`               | `/var/lib/ccs/state/values`    |
| The address list                         | The address signer                | By hand, into `/etc/ccs/`            | `checks/address_list.py`         | `values` and `addresses`       |
| Proposal texts and their merge history   | GitLab: `ccs-proposals`           | `fetch.py`, with `git fetch`         | TLS; the render escapes the text | `/var/lib/ccs/fetch/trees/`    |
| Open merge requests                      | GitLab's merge request API        | `fetch.py`, with `merge_requests.py` | TLS; the render escapes the text | `/var/lib/ccs/in/open.json`    |
| A release: templates, render and scripts | GitHub, signed by two maintainers | `setup.sh`, run by an operator       | `checks/release.py`              | `/usr/local/lib/ccs/releases/` |
| The live site's `status.json`            | The web server                    | The monitor, over Tor                | `checks/snapshot.py`             | The monitor's run folder       |

The push key can only replace `/var/lib/ccs/in/values` and read the values applied last,
and only from the backend's address. The backend stores that answer, up to 1 MB of it,
and never reads it.

Some code only extracts data. `export_tree` in `history.py` reads the merge history, and
`merge_requests.py` reads GitLab's JSON. `monitor.py` rebuilds its merge request
input from `status.json`, and `fetch.py` reads the `gitlab` line. Their output feeds
only the render, which escapes everything it shows, or the fetch schedule.

## Threats

| Attacker controls                                     | Tries to                                                   | Outcome                                                                                                                                                                | Stopped or seen by                                            |
| ----------------------------------------------------- | ---------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| The backend                                           | Show their own address                                     | Refused: not on the address list, so the box shows none, and the monitor alerts                                                                                        | `checks/values.py`, the `addresses` alert                     |
| The backend                                           | Inject markup through a value                              | Refused: each line must match a whole pattern                                                                                                                          | `checks/values.py`                                            |
| The backend                                           | Send a cut-off or doubled file                             | Refused: the file must end with one newer `updated` line. `checks/values.py` drops every line of a repeated proposal                                                   | `checks/values.py`                                            |
| The backend                                           | Change text or stage                                       | Not possible: the web server works both out. A pushed value can make the render leave out text near it, but never a listed address                                     | The render                                                    |
| The backend                                           | Lie about an amount raised, or send no address             | Possible: it changes the percent, or closes a proposal's donation box, but never shows an unlisted address. A false amount is [not detected](#not-detected)            | The `addresses` alert, for a missing address                  |
| The backend                                           | Give one proposal's address to another                     | Refused: each address stays pinned to the first proposal that shows it, and the other proposal's box closes                                                            | `checks/values.py`, the `moved-address` alert                 |
| The backend                                           | Pick a new proposal's first address                        | Possible, but only with a listed address that no proposal showed before. Every listed address pays the CCS wallet, and the backend keeps its books anyway              | Out of scope                                                  |
| The backend                                           | Stop sending                                               | The values go stale, and the web server alerts                                                                                                                         | The `stale-values` alert in `fetch.py`                        |
| The backend                                           | Lie in the `gitlab` line                                   | Extra fetches, or content up to an hour late                                                                                                                           | `fetch.py`, which fetches at least hourly                     |
| One signer's key or machine                           | Ship a release                                             | Refused: a release needs two distinct signers                                                                                                                          | `checks/release.py`                                           |
| Anyone adding an attestation                          | Count as a release signer                                  | Not possible: only the keys in `release-signers.gpg` count, and any other is skipped                                                                                   | `checks/release.py`                                           |
| A revoked or expired signer key                       | Count as a signer                                          | Refused: only a good signature counts                                                                                                                                  | `checks/release.py`, `checks/address_list.py`                 |
| The release host, its account or the network          | Swap files                                                 | Refused: the hash is in the signed file. Withholding a release is possible                                                                                             | `checks/release.py`                                           |
| The repository, through a stolen token or a bad merge | Change the scripts that build and show a release           | A new script runs only after both signers read it: release N-1's scripts build release N                                                                               | The signers, `release.py`                                     |
| An old release or list                                | Roll back                                                  | Refused: a machine goes back by one release at most, and lists arrive only by hand. The monitor alerts when the site's release is not the backend's                    | `install.py`, `checks/release.py`, `release`                  |
| A dependency, in both signers' builds                 | Plant something in templates, CSS, fonts or images         | Seen or refused, with [exceptions](#not-detected): see [A planted dependency](#a-planted-dependency)                                                                   | `release.py`, `checks/build.py`, `checks/site.py`, the render |
| Anyone opening a merge request                        | Put a script, markup, a link or an address in a title      | Escaped or redacted: see [Merge request titles](#merge-request-titles)                                                                                                 | The render                                                    |
| A merged proposal                                     | Add raw HTML, a `javascript:` link, an image or an address | Removed or redacted, with [exceptions](#not-detected): see [Proposal texts](#proposal-texts)                                                                           | The render, `addresses.py`                                    |
| GitHub or GitLab, as an image host                    | Learn who reads a proposal, or serve another image         | Possible: each visitor's browser loads a shown image from its host. The image's URL sits in the page, so the monitor still detects a web server that changes it        | The render, `addresses.py`                                    |
| `qrencode`, through a bug or a planted change         | Show a QR code for another address                         | Refused: `address-list.py` reads each code back with zbar, an unrelated decoder, from the bits the servers draw, before the signer signs. The servers run no encoder   | `address-list.py`                                             |
| A bug in `markdown-it-py`                             | Emit unexpected HTML                                       | Contained: the CSP allows no script. [Not detected](#not-detected)                                                                                                     | nginx                                                         |
| A bug in nginx                                        | Take over the web server                                   | Contained: nginx runs in its own sandbox                                                                                                                               | `web/nginx-sandbox.conf`                                      |
| Anyone on the internet                                | Guess either machine's SSH password                        | Refused: `install.py` stops while sshd's config files let a password alone log in, so reload ssh after a change; `Match` blocks stay the operator's                    | `install.py`                                                  |
| A bug in the render or a template                     | Show a wrong address                                       | Refused, with [exceptions](#not-detected): `checks/site.py` lets each page show only its own address and that address's QR code. The monitor checks its own render too | `publish.py`, the `unlisted` alert                            |
| The network to GitLab                                 | Change fetched content                                     | Refused: `git` and `curl` verify TLS                                                                                                                                   | `fetch.py`                                                    |
| The web server                                        | Serve anything                                             | Detected on the pages the monitor's render makes, redirects included. [Not detected](#not-detected) for visitors it singles out                                        | `monitor.py`                                                  |
| The web server                                        | Show wrong vote counts on the Ideas page                   | [Not detected](#not-detected)                                                                                                                                          | `monitor.py`                                                  |

### A planted dependency

- Text that it changes shows in the diff that both signers read.
- No code of the tag or of a dependency runs online, and each package comes from the
  registry by name and version.
- Templates run in Jinja's sandbox.
- `checks/build.py` and `checks/site.py` refuse what a release may not hold.

### Merge request titles

The render escapes a title, never reads it as Markdown, and replaces any address with
`[address removed]`. It leaves out a title that makes an address with nearby text.

Anyone can still disrupt the Ideas page:

- Two titles that make an address together both disappear. More than 5 that chain into
  one address after another can empty it.
- More than 1000 open merge requests stop its updates, with the `fetch` alert. So do
  several whose files GitLab sends too slowly.

### Proposal texts

Of a proposal's own HTML, the render keeps only `details`, `summary` and `sup`. It also
drops bidi controls.

- Addresses: any block with an address becomes `[address removed]`. The whole text does
  when the address spans blocks, runs around an image, or sits in an attribute. A field
  that makes an address with nearby text is left out.
- Images: one shows only when its URL names a commit on `repo.getmonero.org`, or is an
  upload there or to GitHub, so no author can change it after review. Any other becomes a
  link.
- Size: a body too long, or too costly to render, shows a notice instead.

A merged proposal can still stop the site's updates, with an alert, until it is
reverted. A commit over 5000 files or 10 MB does so, and so does crafted text that runs
the render out of time.

## Not detected

No alert fires for these:

- A false amount raised, from the backend. The monitor renders the same values.
- Closed donation boxes, and anything else that only the monitor sees, once an attacker
  controls the whole backend. The monitor and its heartbeat run there.
- A `markdown-it-py` bug that emits unexpected HTML. The monitor renders the same HTML.
- A web server that serves something else to visitors it singles out, the monitor
  included.
- Wrong vote counts on the Ideas page. They change faster than the site fetches them, so
  the monitor compares the merge requests without them.
- An address pieced together from parts, such as by CSS or a list's numbers, or one in
  look-alike letters. A planted dependency, or a bug in the render or a template, can
  make one. So can a merged proposal, or anyone's merge request title, with other text
  between the parts.
- One proposal's address in another's row of `/index.php/projects`, from a bug in the
  render. The rows name no proposal, so the check refuses only an address of none.
- From a planted dependency: a host pieced together from parts, CSS that covers an
  address, or a link to an unlisted host inside a proposal's text box.
- What a shown image shows. It can be anything, a QR code included, and no address check
  reads it.

The web server can tell the monitor apart from a visitor. The monitor fetches
`status.json` and the pages over two new Tor circuits each run. It asks for each page
with Tor Browser's user agent and `Accept` headers. But curl's TLS and its other headers
still differ from a browser's.

## What the monitor and the render can reach

The two units that send alerts get the alert URL as a systemd credential. The root
scripts read it to post installs. No render can read it, on either machine.

`runner.py` starts each render with `setpriv`, which has the kernel limit it (Landlock).
The render reads only its input, its release, `/usr` and `/proc`, and writes only into
an empty folder. From there `runner.py` takes only pages and QR codes, and none that has
the name of a file of the release. So a flaw in the render cannot change the check, the
values or the live site's files. It can still close them with `chmod`, or end the run,
which stops the site or the monitor.

The monitor renders the merge requests that the web server sends. `checks/snapshot.py`
first limits them to what GitLab itself could send, so a web server can feed the monitor
no more than any GitLab user can. The monitor's unit also runs with
`PrivateNetwork=yes`: it reaches only Tor's socket, so the wallet's RPC stays out of
reach. Of `/home`, `/root`, `/opt`, `/run`, `/srv` and `/var`, it sees only ccs-back's
storage folder, the values, Tor's socket and `/run/reboot-required`. A wallet in any other
folder is safe from an exploit of it only while its files are readable by their owner
alone.
