#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT/images/МД_плакат_A1_Погорєлов.drawio.svg"
OUTPUT="$ROOT/out/МД_плакат_A1_Погорєлов.pdf"

if ! command -v rsvg-convert >/dev/null 2>&1; then
  echo "rsvg-convert is required. Install librsvg to export the poster to PDF." >&2
  exit 1
fi

mkdir -p "$ROOT/out"
rsvg-convert --format=pdf --output="$OUTPUT" "$SOURCE"

echo "PDF: $OUTPUT"
