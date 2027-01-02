"""pnpm and its policies stay pinned, wherever a tool reads them."""

import json
from pathlib import Path

import yaml


def test_a_pull_requests_code_runs_without_secrets_or_write_access():
    """GitHub keeps them from pull_request, and gives them to pull_request_target."""
    text = Path(".github/workflows/check.yml").read_text()
    assert "\npermissions:\n  contents: read\n\n" in text
    assert text.count("permissions:") == 1
    assert "pull_request_target" not in text and "secrets." not in text


def test_both_pnpm_pins_name_the_same_version():
    package = json.loads(Path("package.json").read_text())
    version = package["devEngines"]["packageManager"]["version"]
    assert package["packageManager"] == f"pnpm@{version}"


def test_release_py_pins_the_supply_chain_policies_of_pnpm_workspace_yaml():
    workspace = yaml.safe_load(Path("pnpm-workspace.yaml").read_text())
    release = Path("deploy/signer/release.py").read_text()
    for key in ("minimumReleaseAge", "trustPolicy", "blockExoticSubdeps"):
        assert f"--config.{key}={str(workspace[key]).lower()}" in release
