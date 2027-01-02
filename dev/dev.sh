#!/bin/sh
# Serves the site on http://localhost:4321 and rebuilds it on each change.
#
# Usage: dev/dev.sh
#        run from the repo's root, and reload the page to see a change.
set -eu

mkdir -p .astro
# Astro moves files into its output, which fails from one filesystem to another
out=$(mktemp -d "$PWD/.astro/dev.XXXXXX")
trap 'rm -rf -- "$out"' EXIT
trap 'exit 130' HUP INT TERM

podman build -q -t ccs-render -f dev/Containerfile.render dev >/dev/null
podman run --rm -d --name ccs-dev -p 127.0.0.1:4321:4321 -v "$PWD:/w:ro,z" \
  -v "$out:/out:ro,z" -w /w ccs-render python3 -B dev/serve.py >/dev/null
# only now, so a second preview, which cannot start, leaves the first one running
trap 'rm -rf -- "$out"; podman rm -f -t 1 ccs-dev >/dev/null 2>&1' EXIT
echo "Serving the example data on http://localhost:4321, Ctrl+C stops it"

# polls: a file watcher misses a file that an editor saves by a rename
touch "$out/built"
while true; do
  pnpm build --outDir "$out/dist" && sh dev/render.sh "$out/dist" ||
    echo "The build failed; fix it and save."
  changed=""
  while [ -z "$changed" ]; do
    sleep 1
    touch "$out/next"
    changed=$(find src public example-data deploy/render deploy/checks \
      -newer "$out/built" -print -quit)
  done
  mv "$out/next" "$out/built"
done
