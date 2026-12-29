#!/bin/bash
# Builds build/report.pdf from the Markdown files listed in docs/pdf-order.txt. The same commit always gives the same file.
set -euo pipefail
cd "$(dirname "$0")/.."
image=pandoc/typst@sha256:a4638042e306ab37439a44428383b687c9bc9f4f21fc68f8006e0d9bf9dc624a
mapfile -t files < docs/pdf-order.txt
mkdir -p build
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/data" -w /data \
  -e SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)" "$image" \
  --from gfm+rebase_relative_paths --pdf-engine typst --metadata-file docs/pdf.yaml \
  --metadata date="$(git log -1 --format=%cd --date=format:'%-d %B %Y')" \
  --lua-filter docs/pdf.lua --include-in-header docs/style.typ --output build/report.pdf "${files[@]}"
echo build/report.pdf
