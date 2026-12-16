#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$ROOT/out"

cd "$ROOT"
BASE="$ROOT/out/.presentation-base.pdf"
OUTPUT="$ROOT/out/МД_презентація_Погорєлов.pdf"
POSTER="$ROOT/out/МД_плакат_A1_Погорєлов.pdf"

marp slides/presentation.md \
  --pdf \
  --allow-local-files \
  --html \
  --output "$BASE"

"$ROOT/scripts/build_poster_pdf.sh"

poetry run python - "$BASE" "$POSTER" "$OUTPUT" <<'PY'
import sys

try:
    from pypdf import PdfReader, PdfWriter
except ImportError:
    print("Python package 'pypdf' is required. Install it with: python3 -m pip install pypdf", file=sys.stderr)
    raise

presentation, poster, output = sys.argv[1:]
writer = PdfWriter()

for pdf_path in (presentation, poster):
    reader = PdfReader(pdf_path)
    for page in reader.pages:
        writer.add_page(page)

with open(output, "wb") as output_file:
    writer.write(output_file)
PY

rm -f "$ROOT/out/presentation.pdf"
rm -f "$BASE"
echo "PDF: $OUTPUT"
