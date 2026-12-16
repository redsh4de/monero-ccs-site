# Threat model

**Some attacks can change what visitors see, with no alert.** The worst are a
`markdown-it-py` bug, and a web server singling out visitors. Each row below that says
"not detected" names another.

---

## What checks each input

`guards/` makes every decision to accept or refuse pushed or signed bytes. It reads
each input once, with a size cap, decides on those bytes, and refuses anything
unexpected.

| Input                                    | From                              | Arrives by                                       | Checked by                       | Lands in                       |
| ---------------------------------------- | --------------------------------- | ------------------------------------------------ | -------------------------------- | ------------------------------ |
| Values                                   | ccs-back, on the backend          | `values.py`, then the SSH push                   | `guards/values.py`               | `/var/lib/ccs/state/values`    |
| The address list                         | The address signer                | By hand, into `/etc/ccs/`                        | `guards/values.py`               | `values` and `addresses`       |
| Proposal texts and their merge history   | GitLab: `ccs-proposals`           | `fetch.py`, with `git fetch`                     | TLS; the render escapes the text | `/var/lib/ccs/fetch/trees/`    |
| Open merge requests                      | GitLab's merge request API        | `fetch.py`, with `mrs.py`                        | TLS; the render escapes the text | `/var/lib/ccs/fetch/mr-*/`     |
| A release: templates, render and scripts | GitHub, signed by two maintainers | `install.py`, run by an operator or `upgrade.py` | `guards/release.py`              | `/usr/local/lib/ccs/releases/` |
| The live site's `status.json`            | The web server                    | The monitor, over Tor                            | `guards/snapshot.py`             | The monitor's run folder       |

The push key can only replace `/var/lib/ccs/in/values`, and only from the backend's
address.

Some code only extracts data. `export_tree` in `lib.py` reads the merge history, and
`mrs.py` reads GitLab's JSON. `status.py restore` rebuilds the monitor's merge request
input from `status.json`, and `fetch.py` reads the `gitlab` line. Their output feeds
only the render, which escapes everything it shows, or the fetch schedule.

---

## Threats

| Attacker controls                                     | Tries to                                                   | Outcome                                                                                                                                                                                                                                | Stopped or seen by                               |
| ----------------------------------------------------- | ---------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| The backend                                           | Show their own address                                     | Refused: not on the address list, so the box shows none, and the monitor alerts                                                                                                                                                        | `guards/values.py`, the `addresses` alert        |
| The backend                                           | Inject markup through a value                              | Refused: each line must match a whole pattern                                                                                                                                                                                          | `guards/values.py`                               |
| The backend                                           | Send a cut-off or doubled file                             | Refused: the file must end with one newer `updated` line. `guards/values.py` drops every line of a repeated proposal                                                                                                                   | `guards/values.py`                               |
| The backend                                           | Change text, stage, percent or which box shows             | Not possible: the web server works all of it out. A pushed value can make the render leave out text near it, but never a listed address | The render                                       |
| The backend                                           | Give one proposal's address to another                     | Refused: each address stays pinned to the first proposal that shows it. The site keeps its last good values                                                                                                               | `guards/values.py`, the `stale-values` alert     |
| The backend                                           | Pick a new proposal's first address                        | Possible, but only with a listed address that no proposal showed before. Every listed address pays the CCS wallet, and the backend keeps its books anyway                                                                                                             | Out of scope                                     |
| The backend                                           | Stop sending                                               | The values go stale, and the web server alerts                                                                                                                                                                                         | The `stale-values` alert in `fetch.py`           |
| The backend                                           | Lie in the `gitlab` line                                   | Extra fetches, or content up to an hour late                                                                                                                                                                                           | `fetch.py`, which fetches at least hourly        |
| One signer's key or machine                           | Ship a release                                             | Refused: a release needs two distinct signers                                                                                                                                                                                          | `guards/release.py`                              |
| Anyone adding an attestation                          | Count as a release signer                                  | Not possible: only the keys in `release-signers.gpg` count, and any other is skipped                                                                                                                                                   | `guards/release.py`                              |
| A revoked or expired signer key                       | Count as a signer                                          | Refused: only a good signature counts                                                                                                                                                                                                  | `guards/release.py`, `guards/values.py`          |
| The release host, its account or the network          | Swap files, or rush an upgrade                             | Refused: the hash is in the signed file. `upgrade.py` installs only once 24 hourly checks find the same `SHA256SUMS`, and `install.py` then refuses any other. Delaying an upgrade is possible                                                               | `guards/release.py`, `upgrade.py`                |
| The repository, through a stolen token or a bad merge | Change the scripts that build and show a release           | A new script runs only after both signers read it: release N-1's scripts build release N | The signers, `release.py`                        |
| An old release or list                                | Roll back                                                  | Refused: the version must rise, and lists arrive only by hand. The monitor alerts on a site release older than the backend's, unless they differ only in backend or signer scripts                                                     | `install.py`, `guards/release.py`, `old-release` |
| A dependency, in both signers' builds                 | Plant something in templates, CSS, fonts or images         | Text shows in the diff both signers read. No code of the tag or of a dependency runs online, and each package comes from the registry by name and version. Templates run in Jinja's sandbox. `guards/build.py` and `guards/site.py` refuse what a release may not hold. Not detected: an address or a host pieced together from parts, such as by CSS or a list's numbers, or an address in look-alike letters. Nor CSS that covers an address, or a link to an unlisted host inside a proposal's text box | `release.py`, `guards/build.py`, `guards/site.py`, the render |
| Anyone opening a merge request                        | Put a script, markup, a link or an address in a title      | Escaped, never read as Markdown, and any address replaced with `[address removed]`. A title that makes an address with nearby text is left out, and two such titles can empty the Ideas page. More than 1000 open merge requests, or several whose files GitLab sends too slowly, stop the Ideas page's updates, with the `fetch` alert | The render                                       |
| A merged proposal                                     | Add raw HTML, a `javascript:` link, an image or an address | The render keeps only `details`, `summary` and `sup`, and drops bidi controls. Any block with an address becomes `[address removed]`, or the whole text does when the address spans blocks, runs around an image, or sits in an attribute. A field that makes an address with nearby text is left out. A body too long, or too costly to render, shows a notice instead. A commit over 2000 files or 4 MB stops updates until it is reverted, with an alert. So does crafted text that runs the render out of time. An image shows only when its URL names a commit on `repo.getmonero.org`, or is a GitHub upload, so no author can change it after review. Any other becomes a link. A shown image can show anything, a QR code included, which no address check reads | The render, `safety.py`                          |
| GitHub or GitLab, as an image host                    | Learn who reads a proposal, or serve another image         | Possible: each visitor's browser loads a shown image from its host. The image's URL sits in the page, so the monitor still detects a web server that changes it | The render, `safety.py`                          |
| `qrencode`, through a bug or a planted change         | Show a QR code for another address                         | Refused: `address-list.py` reads each code back with zbar, an unrelated decoder, from the bits the servers draw, before the signer signs. The servers run no encoder                                                                   | `address-list.py`                                |
| A bug in `markdown-it-py`                             | Emit unexpected HTML                                       | Contained, not detected: the CSP allows no script, and the monitor renders the same HTML                                                                                                                                               | nginx                                            |
| A bug in nginx                                        | Take over the web server                                   | Contained: nginx runs in its own sandbox                                                                                                                                                                                               | `web/nginx-sandbox.conf`                         |
| Anyone on the internet                                | Guess either machine's SSH password                        | Refused: `install.py` stops while sshd's config files let a password alone log in, so reload ssh after a change; `Match` blocks stay the operator's                                                                                    | `install.py`                                     |
| A bug in the render or a template                     | Show an address the list lacks                             | Refused: before the switch, `guards/site.py` scans every rendered text file, links and attributes included; the monitor scans its own render too. Not detected: an address pieced together from parts, or in look-alike letters | `update.py`, the `unlisted` alert                |
| The network to GitLab                                 | Change fetched content                                     | Refused: `git` and `curl` verify TLS                                                                                                                                                                                                   | `fetch.py`                                       |
| The web server                                        | Serve anything                                             | Possible for visitors it can single out, the monitor included; otherwise the monitor's compare detects it on the pages its render makes                                                                                                | `monitor.py`                                     |
| The web server                                        | Show wrong vote counts on the Ideas page                   | Not detected: the monitor compares the merge requests with GitLab's without their vote counts, which change faster than the site fetches them                                                                                          | `status.py mrs`                                  |

**The web server can tell the monitor apart from a visitor.** The monitor fetches
`status.json` and the pages over two new Tor circuits each run. It asks for each page
with Tor Browser's user agent and `Accept` headers. But curl's TLS and its other
headers still differ from a browser's.

The two units that send alerts get the alert URL as a systemd credential. The root
scripts read it to post installs and failed upgrades. The web server's render never sees
it. The monitor renders in its own unit, so a flaw in the render there could read it.

The monitor renders the merge requests that the web server sends. `guards/snapshot.py`
first limits them to what GitLab itself could send, so a web server can feed the monitor
no more than any GitLab user can. The monitor's unit also runs with
`PrivateNetwork=yes`: it reaches only Tor's socket, so the wallet's RPC stays out of
reach. Of the backend's files, it sees only ccs-back's storage folder and the values, so
even an exploit of it cannot read the wallet's files.
