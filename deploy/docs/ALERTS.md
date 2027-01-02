# Alerts

Each alert message ends with its alert name in parentheses, such as `(status)` or
`(page-<hash>)`. Look the name up below.

## Web server alerts

Look first in `journalctl -u ccs-fetch -u ccs-publish` on the web server, then in
`journalctl -u ccs-collect -u ccs-push` on the backend. These alerts repeat every 50
minutes, unless the row says otherwise.

| Alert           | Fires when                                                                                                | Usual causes                                                                                    |
| --------------- | --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `stale-values`  | No new values for 10 minutes. Each fetch checks, at least hourly                                          | See [Stale values](#stale-values)                                                               |
| `fetch`         | Fetches from GitLab fail for 50 minutes                                                                   | GitLab down, stalling or slow. A damaged copy of the proposals repairs itself at the next fetch |
| `moved-address` | The backend gives a proposal an address that isn't pinned to it. Repeats daily                            | See [A changed address](#a-changed-address)                                                     |
| `restart`       | A security fix has waited a week for a restart. Repeats daily. Only with Debian's daily security fixes on | A new kernel. Restart the machine: the site is down until it is back                            |

### Stale values

| The journal shows                                                | Cause                                               | What to do                                                                                                                           |
| ---------------------------------------------------------------- | --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `the updated line is missing or in the future`                   | A cut-off push, or clock skew                       | Compare the two machines' clocks                                                                                                     |
| A traceback, or a render that took more than 300 s               | A bug in the render                                 | [Go back a release](../README.md#go-back-a-release). If the old release fails too, a proposal's text causes it: report that proposal |
| `can't read ccs-back's files`, or no recent run of `ccs-collect` | ccs-back stopped, or its JSON is missing or cut off | Check ccs-back on the backend                                                                                                        |
| A refused key                                                    | A key or a machine's address changed                | See [SSH keys and addresses](../README.md#ssh-keys-and-addresses)                                                                    |

### A changed address

Each proposal is pinned to its address. When a push gives that address to another
proposal, or the proposal another address, the donation box closes and `moved-address`
fires at once. The monitor keeps no pins, so it can also report that page as different.

1. Find out why it changed. A merged change in the proposals repository explains a new
   name. Only whoever runs ccs-back can confirm a new address. If nothing explains the
   change, check the backend for a compromise.
2. If the change is right, delete the old pin on the web server. The alert names its
   proposal last, after `shows the address of`, or before `moves off its address`:

   ```sh
   systemctl stop ccs-publish &&
     sed -i '/^pin <name> /d' /var/lib/ccs/state/values
   ```

   The next push, within a minute, adds the new pin.

## Monitor alerts

Look first in `journalctl -u ccs-monitor` on the backend, then on the web server as
above. These alerts fire after 10 minutes, unless the row says otherwise, and repeat
daily.

| Alert                            | Fires when                                                                                                           | Usual causes                                                                                                                                                                                            |
| -------------------------------- | -------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `restart`                        | A security fix has waited a week for a restart. Only with Debian's daily security fixes on                           | A new kernel. Restart the machine                                                                                                                                                                       |
| `key-expiry`                     | A release or address signer's key expires within 30 days or has, or a keyring is missing                             | [Extend that signer's key](RELEASING.md#extend-a-signer-key)                                                                                                                                            |
| `cert-expiry`                    | The site's TLS certificate expires within 14 days, or curl gives no date for it                                      | The ACME client fails to renew: see [TLS certificate renewals](../README.md#tls-certificate-renewals)                                                                                                   |
| `status`                         | The site does not answer, or its `status.json` is malformed                                                          | Tor down, an expired certificate, or the web server down                                                                                                                                                |
| `release`                        | The site runs another release than the backend                                                                       | One machine upgraded without the other, or a site that is not the web server's render                                                                                                                   |
| `commit`                         | The site's commit is not on the branch that ccs-back has checked out                                                 | ccs-back's checkout behind GitLab, as when its `git pull` fails, or content from somewhere other than GitLab                                                                                            |
| `stall`                          | After 1 hour: the site's commit differs from ccs-back's                                                              | The web server's fetch failing: see `fetch`                                                                                                                                                             |
| `snapshot`                       | `status.json`'s merge requests are malformed                                                                         | A site that is not the web server's render: see the journal                                                                                                                                             |
| `merge-requests`                 | After 75 minutes: the site's merge requests differ from GitLab's, or cannot be checked                               | GitLab unreachable over Tor, or the site's merge requests stale: see the journal                                                                                                                        |
| `values`                         | The backend's values are missing or refused                                                                          | No good run of `ccs-collect` since the install: see `journalctl -u ccs-collect -u ccs-monitor`. Page alerts follow                                                                                      |
| `address-list`                   | The address list does not verify, so no donation address shows                                                       | An expired address signer key (`gpg --show-keys /etc/ccs/address-signers.gpg`), or a list and signature that do not match                                                                               |
| `addresses`                      | A proposal taking donations shows no address                                                                         | A list that ran out, `collect.py` leaving a proposal out, two new proposals with one address, or an address that is not the CCS wallet's: see [A changed address](#a-changed-address)                   |
| `list-end`                       | 5% or less of the address list is unused                                                                             | Ask the address signer for [a longer list](RELEASING.md#the-address-list)                                                                                                                               |
| `unlisted`                       | A page of the render shows an address that is not its own or markup the site does not use, or links where it may not | A bug in the render or a template. The web server keeps its site as it was: go back one release                                                                                                         |
| `page-<hash>`, one for each page | After 30 minutes: the page differs from the expected render                                                          | Many pages: the list, the release or the render packages differ between the machines. One page: a body near the render's CPU limit, a page over 10 MB, which the monitor does not read, or a compromise |
| `wrong-address`                  | At once: a page shows an address that is not on the list                                                             | A compromise, or a new list that is on one machine only. Until you know, [close every donation box](../README.md#close-every-donation-box)                                                              |
| `monitor`                        | A run stopped before its last check                                                                                  | `status`, `release`, `commit` or `snapshot` failing. Alone: a crash, a full disk on the backend, Tor too slow for the run's 30 minutes, or a site that fails another check each run                     |

To see `status.json` as the monitor does, run on the backend:

```sh
curl -x socks5h://localhost/run/tor/socks -fsS https://ccs.getmonero.org/status.json
```

## When no alert arrives

Run `journalctl -u ccs-monitor -u ccs-fetch | grep 'alert not sent'` on both machines.
Usual causes: the channel refuses posts, Tor is down, or `/etc/ccs/alert_url` is empty.

A heartbeat URL tells you when the monitor or Tor stops, or a due alert cannot go out:
see step 5 of [Switch over](../README.md#switch-over). When a request fails, the journal
says `heartbeat not sent`.

## Install messages

Each install posts `ccs install: site-vN, <role> role`. This is not an alert: it carries
no alert name, and does not repeat.

## How alerts work

An alert goes out only when its check still fails at the end of its hold.

- It goes out again after each repeat. When the check passes, one "resolved" message
  with the same name and text follows.
- The hold counts from the first failing run since the last pass. The monitor runs every
  15 to 25 minutes, so a 10-minute hold alerts on its second failing run.
- When `status`, `release`, `commit` or `snapshot` fails, the run stops there, and
  `monitor` fails too. Later checks neither fire nor resolve until it passes.
- Each run sends up to 20 messages in one post, page alerts last, and all to the journal.
  The next run sends the rest, and any the post failed to send.
- Each failing check has one file in `/run/ccs-fetch/alerts/` on the web server, or
  `/run/private/ccs-monitor/alerts/` on the backend. It holds
  `<since> <sent> <message>`, with Unix times.
- These files are in memory, so a full disk cannot stop an alert. After a reboot, each
  hold starts again, and an alert that was out can repeat early.

To pause alerts during known work, empty `/etc/ccs/alert_url`. Alerts that come due
meanwhile go out once you restore it, and while one is due the heartbeat stops.
