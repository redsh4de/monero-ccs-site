"""Where the deploy scripts find things: the settings, the keys and the data folders."""

import os
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
# an installed DEPLOY is releases/<N>/deploy, so the release's folder name is its number
INSTALLED_DIR = DEPLOY.parent
INSTALLED_VERSION = INSTALLED_DIR.name
# defaults for ccs.getmonero.org, which /etc/ccs/config overrides. SITE does not move
# the names in nginx.conf and site-hosts, which only a release changes.
CCS_DIR = Path(os.environ.get("CCS_DIR", "/var/lib/ccs"))
GITLAB_API = os.environ.get(
    "GITLAB_API",
    "https://repo.getmonero.org/api/v4/projects/monero-project%2Fccs-proposals",
)
PROPOSALS_GIT = os.environ.get(
    "PROPOSALS_GIT", "https://repo.getmonero.org/monero-project/ccs-proposals.git"
)
SITE = os.environ.get("SITE", "https://ccs.getmonero.org")
ETC = Path("/etc/ccs")
RELEASE_SIGNERS = ETC / "release-signers.gpg"
ADDRESS_SIGNERS = ETC / "address-signers.gpg"
ADDRESS_LIST = ETC / "addresses.txt"
IN_DIR = CCS_DIR / "in"
WEB_STATE_DIR = CCS_DIR / "state"
