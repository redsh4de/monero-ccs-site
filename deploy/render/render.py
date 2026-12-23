"""Render the site's data pages from the input folder.

Usage: render.py <input-dir> <templates-dir> <out-dir>

  <input-dir>      the render's input, as render/README.md describes it
  <templates-dir>  the Jinja templates, dist/templates in a release
  <out-dir>        where the pages go

Also writes <out-dir>.spans, where each proposal page holds its body, for
guards/site.py.
"""

import itertools
import json
import sys
from collections.abc import Mapping
from email.utils import format_datetime
from html import escape
from pathlib import Path

import jinja2.sandbox
from jinja2 import nodes
from markupsafe import Markup

# python3 -I leaves this folder off the import path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bodies  # noqa: E402
import content  # noqa: E402
import inputs  # noqa: E402
import qr  # noqa: E402
import safety  # noqa: E402

# all a template may use, so no page shows chance, such as a random pick, and
# the monitor renders the same site
NODES = tuple(
    getattr(nodes, name)
    for name in "Output TemplateData If For Name Const Getattr Getitem Compare"
    " Operand And Or Not".split()
)

# bytes, about seven times the whole site, so a template cannot fill the disk
OUTPUT_CAP = 100_000_000


def check_template(template: nodes.Template, name: str) -> None:
    """Stop the render on a template that uses more than NODES, range and length."""
    for node in template.find_all(nodes.Node):
        if isinstance(node, nodes.Call):
            known = node.node == nodes.Name("range", "load") and not node.kwargs
        elif isinstance(node, nodes.Filter):
            known = node.name == "length" and not node.args
        else:
            known = isinstance(node, NODES)
        if not known:
            raise ValueError(f"{name} uses {type(node).__name__}, which no page needs")


def shown(value: object) -> Markup:
    """Return a printed value as the page holds it: escaped, without bidi controls."""
    if isinstance(value, str):
        value = value.translate(safety.BIDI_CONTROLS)
    return Markup.escape(value)


class Render:
    """One run of the render: the listed addresses, and how much its pages hold."""

    def __init__(self, listed: set[str]) -> None:
        self.listed = listed
        self.spent = 0

    def spend(self, size: int) -> None:
        """Count bytes of the pages, and stop the render once they pass OUTPUT_CAP."""
        self.spent += size
        if self.spent > OUTPUT_CAP:
            sys.exit(f"render: the pages hold more than {OUTPUT_CAP} bytes")

    def fill(
        self, template: jinja2.Template, values: Mapping[str, object], decodes: int = 1
    ) -> tuple[str, dict[str, range]]:
        """Return the page, and where each value that it prints lies."""
        parts = []
        for part in template.generate(values):
            self.spend(len(part.encode()))
            parts.append(part)
        return kept(parts, self.listed, decodes)


# so Jinja calls this as it renders, for constants too
@jinja2.pass_eval_context
def printed(_: object, value: object) -> object:
    """Return what a template prints as Markup, which its own text never is."""
    # an object's text holds its place in memory, so two renders would differ
    if not isinstance(value, (str, int, float, jinja2.Undefined)):
        raise TypeError(f"a template prints a {type(value).__name__}")
    return shown(value)


def templates(folder: Path, names: list[str]) -> dict[str, jinja2.Template]:
    """Compile every template up front, so a broken one stops the render early."""
    # sandboxed, as a dependency of the build could change a template
    loader = jinja2.FileSystemLoader(folder, encoding="utf-8")
    env = jinja2.sandbox.ImmutableSandboxedEnvironment(
        loader=loader,
        finalize=printed,
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        # Astro writes the templates, and these do not clash with its braces
        variable_start_string="[[",
        variable_end_string="]]",
        block_start_string="[%",
        block_end_string="%]",
        comment_start_string="[#",
        comment_end_string="#]",
    )
    for name in names:
        check_template(env.parse(loader.get_source(env, f"{name}.html")[0]), name)
    pages = {name: env.get_template(f"{name}.html") for name in names}
    return {**pages, "feed": env.from_string(FEED)}


def kept(
    parts: list[str], listed: set[str], decodes: int = 1
) -> tuple[str, dict[str, range]]:
    """Return the parts as one text, and where each printed value lies in it.

    A value that shows an address the list lacks, alone or with the text near it,
    is left out, so no data makes guards/site.py refuse a file.
    """
    values = {i: part for i, part in enumerate(parts) if isinstance(part, Markup)}
    may_go = [i for i, value in values.items() if not stays(value, listed, decodes)]
    for passes in range(2):
        text, spans = joined(parts)
        found = list(safety.unlisted(text, listed, decodes))
        out = [
            i
            for i in may_go
            if any(s < spans[i].stop and spans[i].start < e for _, s, e in found)
        ]
        if not out:
            break
        # on a second find, every value that may go goes, so no data can chain finds
        for i in may_go if passes else out:
            parts[i] = ""
    text, spans = joined(parts)
    return text, {value: spans[i] for i, value in values.items()}


def joined(parts: list[str]) -> tuple[str, list[range]]:
    """Return the parts as one text, and where each lies."""
    ends = [0, *itertools.accumulate(map(len, parts))]
    return "".join(parts), [range(*pair) for pair in itertools.pairwise(ends)]


def stays(text: str, listed: set[str], decodes: int) -> bool:
    """Return whether a value stays, such as a wallet's link: a listed address only."""
    return not listed.isdisjoint(safety.ADDRESS.findall(text)) and not any(
        safety.unlisted(text, listed, decodes)
    )


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


FEED = """<rss version="2.0"><channel><title>Monero CCS: Funding Required</title>\
<link>[[ site ]]/funding-required/</link>\
<description>Proposals that need funding</description>\
[% for item in items %]<item><title>[[ item.title ]]</title>\
<link>[[ item.link ]]</link><guid>[[ item.link ]]</guid>\
[% if item.date %]<pubDate>[[ item.date ]]</pubDate>[% endif %]\
<description>[[ item.description ]]</description></item>[% endfor %]\
</channel></rss>"""


def feed_items(
    proposals: list[content.Proposal], site_url: str
) -> list[dict[str, str]]:
    return [
        {
            "title": it.title,
            "link": site_url + it.url,
            "date": format_datetime(it.day) if it.day else "",
            # a reader shows it as HTML, so it is escaped here and again as it prints
            "description": escape(
                f"Raised {it.raised} of {it.amount} XMR, by {it.author}"
            ),
        }
        for it in proposals
    ]


def write_proposals(
    run: Render,
    template: jinja2.Template,
    proposals: list[content.Proposal],
    out: Path,
) -> None:
    """Write each proposal's page and where its body lies."""
    spans = {}
    Path(f"{out}.spans").unlink(missing_ok=True)
    for proposal in proposals:
        body = Markup(bodies.render(proposal.markdown))
        text, values = run.fill(template, {"it": proposal, "body": body})
        at = values.get(shown(body), range(0))
        spans[proposal.file] = [at.start, at.stop]
        write(out / proposal.file, text)
    # JSON, as a proposal's file name may hold any character
    write(Path(f"{out}.spans"), json.dumps(spans))


def write_lists(
    run: Render, pages: dict[str, jinja2.Template], site: content.Site, out: Path
) -> None:
    """Write the home, stage and donate pages, and the projects JSON."""
    shared = {"counts": site.counts, "home": site.home}
    write(out / "index.html", run.fill(pages["home"], shared)[0])
    for page, cards in site.stage_pages.items():
        text, _ = run.fill(pages[page], {"cards": cards, **shared})
        write(out / page / "index.html", text)
    donate, _ = run.fill(pages["donate"], {"it": {"address": site.general_fund}})
    write(out / "donate" / "index.html", donate)
    write(out / "index.php" / "projects", json.dumps({"data": site.projects}))


def write_qr_codes(addresses: set[str], codes: dict[str, str], out: Path) -> None:
    for address in sorted(addresses):
        path = out / "qr" / f"{address}.png"
        path.parent.mkdir(exist_ok=True)
        rows = qr.modules(codes[address])
        if rows is None:
            raise ValueError(f"the QR code of {address} does not decode")
        path.write_bytes(qr.png(rows))


def main() -> None:
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    in_dir, template_dir, out = (Path(arg) for arg in sys.argv[1:4])

    given = inputs.read(in_dir)
    site = content.build(given)
    run = Render(set(given.qr_codes))
    names = ["home", "proposal", "donate", *site.stage_pages]
    pages = templates(template_dir, names)
    write_proposals(run, pages["proposal"], site.proposals, out)
    write_lists(run, pages, site, out)
    items = feed_items(site.in_stage("funding-required"), given.site_url)
    feed, _ = run.fill(pages["feed"], {"site": given.site_url, "items": items}, 2)
    write(out / "feed.xml", feed)
    write_qr_codes(site.addresses_shown, given.qr_codes, out)


if __name__ == "__main__":
    main()
