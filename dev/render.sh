#!/bin/sh
# Renders example-data/ into a build, dist/ by default, with production's tool versions.
#
# Usage: dev/render.sh [<dist>]
#        run from the repo's root, after `pnpm build`.
set -eu
dist=${1:-$PWD/dist}

podman build -q -t ccs-render -f dev/Containerfile.render dev >/dev/null
podman run --rm --network=none -v "$PWD:/w:ro,z" -v "$dist:/out:z" -w /w ccs-render \
  python3 -B deploy/render/render.py example-data /out/templates /out >/dev/null
