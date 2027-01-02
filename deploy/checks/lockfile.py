"""pnpm's lockfile, which must take every package from the registry."""

import re

from checks.common import Reject, lines, read_capped


LOCKFILE_CAP = 10_000_000

# each value ends on its own row, so YAML splits the rows as these patterns do
PLAIN = r"[A-Za-z0-9.^~=(](?:(?!: | #|:\n| \n)[ -~])*+"
QUOTED = r"'(?:[ -&(-~]|'')*+'"
SCALAR = rf"(?:{QUOTED}|{PLAIN})"
# a flat list or map, with no anchor, alias, tag, comment or double quote in it, and a
# single quote only where YAML starts a string
FLOW = rf"(?:(?:(?<=[\[{{])|(?<=[,:] )){QUOTED}|[ $%()+-Z^-z|~]|(?<=[.0-9])\*)*+"
VALUE = rf"(?:{SCALAR}|\[{FLOW}\]|\{{{FLOW}\}})"
NAME = rf"(?:{QUOTED}|[A-Za-z0-9.][A-Za-z0-9._/-]*+)"
SEMVER = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
PACKAGE = rf"(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*@{SEMVER}"
PEERS = r"(?:\([A-Za-z0-9@./()_~+-]*\))?"
SETTING = rf"  {NAME}: {SCALAR}\n"
RANGES = rf"\n(?:      {NAME}: {SCALAR}\n)++"
# an entry of each section, with every row that pnpm writes for it
ENTRIES = {
    "settings": SETTING,
    "overrides": SETTING,
    "ignoredOptionalDependencies": rf"  - {SCALAR}\n",
    "importers": rf"  {NAME}:\n(?:    {NAME}:(?: \{{\}}\n|\n(?:      {NAME}:\n"
    rf"        specifier: {SCALAR}\n        version: {SEMVER}{PEERS}\n)++))++",
    "packages": rf"  ('?){PACKAGE}\1:\n"
    r"    resolution: \{integrity: sha512-[A-Za-z0-9+/]+=*\}\n"
    rf"(?:    (?:cpu|deprecated|engines|hasBin|libc|os): {VALUE}\n"
    rf"|    bundledDependencies:\n(?:      - {SCALAR}\n)++"
    rf"|    peerDependencies:{RANGES}"
    rf"|    peerDependenciesMeta:\n(?:      {NAME}:\n        optional: true\n)++)*+",
    "snapshots": rf"  ('?){PACKAGE}{PEERS}\1:(?: \{{\}}\n|\n(?:    optional: true\n"
    rf"|    (?:dependencies|optionalDependencies):{RANGES}"
    rf"|    transitivePeerDependencies:\n(?:      - {SCALAR}\n)++)++)",
}
SECTION = rf"(?:---\nlockfileVersion: '9\.0'\n\n)?({'|'.join(ENTRIES)}):\n|\n"


def check_lockfile(path: str) -> None:
    """Refuse a pnpm lockfile that takes a package from elsewhere than the registry.

    pnpm's supply-chain policies judge a package only by its name and version.
    Each entry must be one that pnpm writes, so no YAML parser reads it otherwise.
    """
    rows = lines(read_capped(path, LOCKFILE_CAP, "lockfile"), "lockfile")
    text = "".join(f"{row}\n" for row in rows)
    section, at = "settings", 0
    while at < len(text):
        found = re.compile(SECTION).match(text, at)
        if found:
            section = found[1] or section
        else:
            found = re.compile(ENTRIES[section]).match(text, at)
        if not found:
            row = text.count("\n", 0, at) + 1
            entry = text[at:].split("\n")[0].strip()[:80]
            raise Reject(
                f"lockfile: the entry at row {row} is not one that pnpm writes for a"
                f" package from the registry: {entry}"
            )
        at = found.end()
