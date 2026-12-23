# The render

`render.py` fills the templates with data from an input folder. It writes the home,
stage, proposal and donate pages, `/index.php/projects`, and `/feed.xml`, the RSS feed
of Funding Required. For its arguments, see its docstring.

To run it on `example-data/`, use `pnpm render` after `pnpm build`. Both that and
`pnpm dev` run it in the image of `dev/Containerfile.render`, with production's versions
of Python and the Debian packages it needs.

The input folder holds:

| Path             | Contents                                                   | Source                   |
| :--------------- | :--------------------------------------------------------- | :----------------------- |
| `proposals/*.md` | The proposal files                                         | ccs-proposals repository |
| `mr/open.json`   | The open merge requests, with the files that each one adds | GitLab API               |
| `mr/merged.tsv`  | The merge request that added each file                     | ccs-proposals history    |
| `values`         | Amounts raised, contributions and addresses                | Backend                  |
| `addresses`      | The verified address list, with each address's QR code     | Address list             |
| `site`           | The address the site is served at, for the feed's links    | `SITE` in the config     |
