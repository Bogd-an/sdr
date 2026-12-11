#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$ROOT/out"

cd "$ROOT"
marp slides/presentation.md \
  --pdf \
  --allow-local-files \
  --html \
  --output 'out/МД_презентація_Погорєлов.pdf'

rm -f "$ROOT/out/presentation.pdf"
echo "PDF: $ROOT/out/МД_презентація_Погорєлов.pdf"
