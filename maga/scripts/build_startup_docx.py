#!/usr/bin/env python3
"""Build a standalone DOCX (and optionally PDF) for the startup chapter."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from docx_layout import export_pdf, format_docx_layout


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "06_rozdil5_startup.md"
REFERENCE_DOC = ROOT / "templates" / "kpi_dstu_magister.docx"
DEFAULT_OUTPUT = ROOT / "МД_стартап_Погорєлов.docx"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": WORD_NS}


def remove_first_page_header_difference(docx: Path) -> None:
    """Use the normal page header on page one of this standalone chapter."""
    document_part = "word/document.xml"
    with zipfile.ZipFile(docx, "r") as source:
        content = source.read(document_part)
        document = ET.fromstring(content)
        changed = False
        for title_page in document.findall(".//w:titlePg", NS):
            parent = next(
                (node for node in document.iter() if title_page in list(node)),
                None,
            )
            if parent is not None:
                parent.remove(title_page)
                changed = True
        if not changed:
            return

        with tempfile.NamedTemporaryFile(
            dir=docx.parent, suffix=".docx", delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
        try:
            with zipfile.ZipFile(temporary_path, "w") as destination:
                for item in source.infolist():
                    data = (
                        ET.tostring(document, encoding="utf-8", xml_declaration=True)
                        if item.filename == document_part
                        else source.read(item.filename)
                    )
                    destination.writestr(item, data)
            temporary_path.chmod(docx.stat().st_mode & 0o777)
            temporary_path.replace(docx)
        finally:
            temporary_path.unlink(missing_ok=True)


def build_docx(output: Path) -> None:
    pandoc = shutil.which("pandoc")
    if pandoc is None:
        raise RuntimeError("Pandoc is required; install it and make it available in PATH.")
    if not SOURCE.is_file():
        raise FileNotFoundError(f"Startup chapter not found: {SOURCE}")
    if not REFERENCE_DOC.is_file():
        raise FileNotFoundError(f"Reference template not found: {REFERENCE_DOC}")

    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            pandoc,
            str(SOURCE),
            "--from=markdown",
            "--to=docx",
            f"--reference-doc={REFERENCE_DOC}",
            "--metadata=lang:uk-UA",
            f"--output={output}",
        ],
        cwd=ROOT,
        check=True,
    )
    remove_first_page_header_difference(output)
    format_docx_layout(output)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate the standalone startup-chapter DOCX."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"DOCX output path (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--pdf",
        action="store_true",
        help="Also export a PDF with the same base name (requires LibreOffice).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output = args.output.expanduser().resolve()
    try:
        build_docx(output)
        print(f"Created {output}")
        if args.pdf:
            pdf = output.with_suffix(".pdf")
            export_pdf(output, pdf)
            print(f"Created {pdf}")
    except (OSError, RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
