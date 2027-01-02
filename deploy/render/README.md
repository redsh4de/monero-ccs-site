# The render

`render.py` fills the templates with data from an input folder. It writes the home,
stage, proposal and donate pages, a page for each old name of a proposal, the QR codes,
`/index.php/projects`, and `/feed.xml`, the RSS feed of Funding Required. For its
arguments, see its docstring.

To run it on `example-data/`, use `pnpm render` after `pnpm build`. Both that and
`pnpm dev` run it in the image of `dev/Containerfile.render`, with production's versions
of Python and the Debian packages it needs.

The input folder holds:

| Path             | Contents                                                   | Source                   |
| :--------------- | :--------------------------------------------------------- | :----------------------- |
| `proposals/*.md` | The proposal files                                         | ccs-proposals repository |
| `mr/open.json`   | The open merge requests, with the files that each one adds | GitLab API               |
| `mr/merged.tsv`  | Each file: its merge request, the day, and its old names   | ccs-proposals history    |
| `values`         | Amounts raised, contributions and addresses                | Backend                  |
| `addresses`      | The verified address list, with each address's QR code     | Address list             |
| `site`           | The site's address, for links in the JSON and the feed     | `SITE` in the config     |
