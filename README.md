# Monero CCS site

The website of the Monero Community Crowdfunding System, ccs.getmonero.org. It is static
HTML with no client-side JavaScript, served by nginx.

[Astro](https://astro.build) builds the pages. The ones in `src/pages/templates/` are
Jinja templates: Astro leaves their `[[ ]]` and `[% %]` marks in, and
[the render](deploy/render/README.md) fills them with proposal data. Both servers run
the render, but neither runs Node.

- Run the live site: [deploy/README.md](deploy/README.md)
- How it works: [ARCHITECTURE.md](deploy/docs/ARCHITECTURE.md)
- Build and sign a release: [RELEASING.md](deploy/docs/RELEASING.md)

## Development

**Use an account that holds no keys or tokens.** Every pnpm command runs the
dependencies' code as you. If you are a maintainer, first follow
[Maintainer setup](deploy/docs/RELEASING.md#maintainer-setup).

You need Node 22.23.4 or later, pnpm 11.4 or later, and podman.

```sh
pnpm install
pnpm dev
```

This serves the site at http://localhost:4321 with the sample data in `example-data/`.
It rebuilds on each change. Reload the page to see it.

To see the pages of someone's pull request without running its code, download `site` from
its `check` run and unpack it into `site/`. Then serve it from your own checkout, under the
live site's rules against scripts, on http://localhost:4321. Run `pnpm dev` once before, as
it builds the image:

```sh
podman run --rm -p 127.0.0.1:4321:4321 -v "$PWD:/w:ro,z" -v ./site:/out/dist:ro,z -w /w \
  localhost/ccs-render python3 -B dev/serve.py
```

| Command            | Action                                                                 |
| :----------------- | :--------------------------------------------------------------------- |
| `pnpm build`       | Build the static pages and templates into `dist/`                      |
| `pnpm render`      | Fill the templates in `dist/` with `example-data/`, after `pnpm build` |
| `pnpm check`       | Check types, lint and formatting                                       |
| `pnpm format`      | Format with Prettier                                                   |
| `pnpm test`        | Lint the Python and shell, then run `tests/`                           |
| `pnpm test:deploy` | Build, then run the [deploy tests](tests/deploy/README.md)             |

Put a test of a rule in `tests/`, in the file for what it guards, such as
`test_site.py`. Put a test of a deploy script in `tests/deploy/`, in the file named
after the script.
