"""Where the deploy scripts find things: the settings, the keys and the data folders."""

import os
from pathlib import Path
from urllib.parse import quote

DEPLOY = Path(__file__).resolve().parents[1]
# an installed DEPLOY is releases/<N>/deploy, so the release's folder name is its number
INSTALLED_DIR = DEPLOY.parent
INSTALLED_VERSION = INSTALLED_DIR.name
GITLAB = "https://repo.getmonero.org/"
PROPOSALS = "monero-project/ccs-proposals"
# defaults for ccs.getmonero.org, which /etc/ccs/config overrides. SITE and CCS_DIR do
# not move the names and folders in nginx.conf, site-hosts and the units, which only a
# release changes.
CCS_DIR = Path(os.environ.get("CCS_DIR", "/var/lib/ccs"))
GITLAB_API = os.environ.get(
    "GITLAB_API", f"{GITLAB}api/v4/projects/{quote(PROPOSALS, safe='')}"
)
PROPOSALS_GIT = os.environ.get("PROPOSALS_GIT", f"{GITLAB}{PROPOSALS}.git")
SITE = os.environ.get("SITE", "https://ccs.getmonero.org")
ETC = Path("/etc/ccs")
RELEASE_SIGNERS = ETC / "release-signers.gpg"
ADDRESS_SIGNERS = ETC / "address-signers.gpg"
ADDRESS_LIST = ETC / "addresses.txt"
IN_DIR = CCS_DIR / "in"
WEB_STATE_DIR = CCS_DIR / "state"
