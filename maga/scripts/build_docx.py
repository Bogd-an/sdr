#!/usr/bin/env python3
"""Build a thesis DOCX from Markdown using a fixed KPI/DSTU front-matter template."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePosixPath

from docx_layout import export_pdf, format_docx_layout, update_docx_toc


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEMPLATE = ROOT / "templates" / "kpi_dstu_magister.docx"
MERMAID_CACHE_DIR = ROOT / ".cache" / "mermaid"
MERMAID_RENDER_OPTIONS = ("-b", "white", "--size", "4800", "-s", "4")
STATIC_SOURCE_NAMES = {
    "00_tytul.md",
    "00_deklaraciya.md",
    "00_zavdannya.md",
    "00_content.md",
}
DEFAULT_BODY_NAMES = [
    "00_referat.md",
    "00_perelik_skorochennya.md",
    "01_vstup.md",
    "02_rozdil1.md",
    "03_rozdil2.md",
    "04_rozdil3.md",
    "05_rozdil4.md",
    "06_rozdil5_startup.md",
    "07_vysnovky.md",
    "08_spysok_dzherel.md",
    "09_dodatok_a_formuly.md",
    "10_dodatok_b_filtry.md",
    "11_dodatok_c_tablytsi.md",
    "12_dodatok_d_vygotovlennya_filtriv.md",
    "13_dodatok_e_software_ui.md",
    "14_dodatok_e_antenny.md",
]

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
XML = "http://www.w3.org/XML/1998/namespace"
NS = {"w": W, "r": R, "pr": PR, "ct": CT}
ET.register_namespace("w", W)
ET.register_namespace("r", R)
ET.register_namespace("rel", PR)
ET.register_namespace("", CT)


def qn(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}"


def pandoc_version() -> None:
    if shutil.which("pandoc") is None:
        raise RuntimeError("Pandoc is required. Install it from https://pandoc.org/installing.html.")


def run_pandoc(arguments: list[str]) -> None:
    subprocess.run(["pandoc", *arguments], check=True, cwd=ROOT)


def _serialize_xml(element: ET.Element, default_namespace: str) -> bytes:
    ET.register_namespace("", default_namespace)
    return ET.tostring(element, encoding="utf-8", xml_declaration=True)


def _set_font(run_properties: ET.Element, size: int = 28, bold: bool = False) -> None:
    fonts = run_properties.find("w:rFonts", NS)
    if fonts is None:
        fonts = ET.SubElement(run_properties, qn(W, "rFonts"))
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn(W, key), "Times New Roman")
    font_size = run_properties.find("w:sz", NS)
    if font_size is None:
        font_size = ET.SubElement(run_properties, qn(W, "sz"))
    font_size.set(qn(W, "val"), str(size))
    complex_size = run_properties.find("w:szCs", NS)
    if complex_size is None:
        complex_size = ET.SubElement(run_properties, qn(W, "szCs"))
    complex_size.set(qn(W, "val"), str(size))
    bold_tag = run_properties.find("w:b", NS)
    if bold:
        if bold_tag is None:
            ET.SubElement(run_properties, qn(W, "b"))
    elif bold_tag is not None:
        run_properties.remove(bold_tag)
    color = run_properties.find("w:color", NS)
    if color is None:
        color = ET.SubElement(run_properties, qn(W, "color"))
    color.set(qn(W, "val"), "000000")


def _style_element(styles: ET.Element, style_id: str) -> ET.Element | None:
    return next(
        (
            style
            for style in styles.findall("w:style", NS)
            if style.get(qn(W, "styleId")) == style_id
        ),
        None,
    )


def _add_title_style(styles: ET.Element, style_id: str, alignment: str) -> None:
    style = _style_element(styles, style_id)
    if style is None:
        style = ET.SubElement(
            styles,
            qn(W, "style"),
            {qn(W, "type"): "paragraph", qn(W, "styleId"): style_id},
        )
    name = style.find("w:name", NS)
    if name is None:
        name = ET.SubElement(style, qn(W, "name"))
    name.set(qn(W, "val"), style_id)
    based_on = style.find("w:basedOn", NS)
    if based_on is None:
        based_on = ET.SubElement(style, qn(W, "basedOn"))
    based_on.set(qn(W, "val"), "Normal")
    paragraph = style.find("w:pPr", NS)
    if paragraph is None:
        paragraph = ET.SubElement(style, qn(W, "pPr"))
    justification = paragraph.find("w:jc", NS)
    if justification is None:
        justification = ET.SubElement(paragraph, qn(W, "jc"))
    justification.set(qn(W, "val"), alignment)
    spacing = paragraph.find("w:spacing", NS)
    if spacing is None:
        spacing = ET.SubElement(paragraph, qn(W, "spacing"))
    spacing.attrib.update(
        {
            qn(W, "before"): "0",
            qn(W, "after"): "0",
            qn(W, "line"): "280",
            qn(W, "lineRule"): "auto",
        }
    )
    indentation = paragraph.find("w:ind", NS)
    if indentation is None:
        indentation = ET.SubElement(paragraph, qn(W, "ind"))
    indentation.attrib.clear()
    indentation.set(qn(W, "firstLine"), "0")
    run_properties = style.find("w:rPr", NS)
    if run_properties is None:
        run_properties = ET.SubElement(style, qn(W, "rPr"))
    _set_font(run_properties)


def _set_toc_style_indents(styles: ET.Element) -> None:
    for level in range(1, 4):
        style = _style_element(styles, f"TOC{level}")
        if style is None:
            raise RuntimeError(f"Template is missing the TOC{level} paragraph style.")
        paragraph = style.find("w:pPr", NS)
        if paragraph is None:
            paragraph = ET.SubElement(style, qn(W, "pPr"))
        indentation = paragraph.find("w:ind", NS)
        if indentation is None:
            indentation = ET.SubElement(paragraph, qn(W, "ind"))
        for duplicate in paragraph.findall("w:ind", NS)[1:]:
            paragraph.remove(duplicate)
        indentation.attrib.pop(qn(W, "firstLine"), None)
        indentation.attrib.pop(qn(W, "hanging"), None)
        indentation.set(qn(W, "left"), str((level - 1) * 360))


def _configure_styles(styles_xml: bytes) -> bytes:
    styles = ET.fromstring(styles_xml)
    normal = _style_element(styles, "Normal")
    if normal is None:
        raise RuntimeError("Pandoc reference document is missing the Normal style.")
    normal_rpr = normal.find("w:rPr", NS)
    if normal_rpr is None:
        normal_rpr = ET.SubElement(normal, qn(W, "rPr"))
    _set_font(normal_rpr)
    normal_ppr = normal.find("w:pPr", NS)
    if normal_ppr is None:
        normal_ppr = ET.SubElement(normal, qn(W, "pPr"))
    spacing = normal_ppr.find("w:spacing", NS)
    if spacing is None:
        spacing = ET.SubElement(normal_ppr, qn(W, "spacing"))
    spacing.attrib.update(
        {
            qn(W, "before"): "0",
            qn(W, "after"): "0",
            qn(W, "line"): "360",
            qn(W, "lineRule"): "auto",
        }
    )
    indent = normal_ppr.find("w:ind", NS)
    if indent is None:
        indent = ET.SubElement(normal_ppr, qn(W, "ind"))
    indent.set(qn(W, "firstLine"), "709")
    alignment = normal_ppr.find("w:jc", NS)
    if alignment is None:
        alignment = ET.SubElement(normal_ppr, qn(W, "jc"))
    alignment.set(qn(W, "val"), "both")
    body_text = _style_element(styles, "BodyText")
    if body_text is not None:
        body_ppr = body_text.find("w:pPr", NS)
        if body_ppr is None:
            body_ppr = ET.SubElement(body_text, qn(W, "pPr"))
        body_spacing = body_ppr.find("w:spacing", NS)
        if body_spacing is None:
            body_spacing = ET.SubElement(body_ppr, qn(W, "spacing"))
        body_spacing.attrib.update(
            {
                qn(W, "before"): "0",
                qn(W, "after"): "0",
                qn(W, "line"): "360",
                qn(W, "lineRule"): "auto",
            }
        )

    for level in range(1, 4):
        heading = _style_element(styles, f"Heading{level}")
        if heading is None:
            continue
        heading_rpr = heading.find("w:rPr", NS)
        if heading_rpr is None:
            heading_rpr = ET.SubElement(heading, qn(W, "rPr"))
        _set_font(heading_rpr, bold=True)
        heading_ppr = heading.find("w:pPr", NS)
        if heading_ppr is None:
            heading_ppr = ET.SubElement(heading, qn(W, "pPr"))
        keep_next = heading_ppr.find("w:keepNext", NS)
        if keep_next is None:
            ET.SubElement(heading_ppr, qn(W, "keepNext"))
        heading_spacing = heading_ppr.find("w:spacing", NS)
        if heading_spacing is None:
            heading_spacing = ET.SubElement(heading_ppr, qn(W, "spacing"))
        heading_spacing.attrib.update(
            {qn(W, "before"): "240", qn(W, "after"): "120"}
        )
        if level == 1:
            page_break = heading_ppr.find("w:pageBreakBefore", NS)
            if page_break is None:
                ET.SubElement(heading_ppr, qn(W, "pageBreakBefore"))
            heading_alignment = heading_ppr.find("w:jc", NS)
            if heading_alignment is None:
                heading_alignment = ET.SubElement(heading_ppr, qn(W, "jc"))
            heading_alignment.set(qn(W, "val"), "center")
        else:
            heading_alignment = heading_ppr.find("w:jc", NS)
            if heading_alignment is not None:
                heading_ppr.remove(heading_alignment)
    toc_heading = _style_element(styles, "TOCHeading")
    if toc_heading is not None:
        toc_ppr = toc_heading.find("w:pPr", NS)
        if toc_ppr is None:
            toc_ppr = ET.SubElement(toc_heading, qn(W, "pPr"))
        based_on = toc_heading.find("w:basedOn", NS)
        if based_on is None:
            based_on = ET.SubElement(toc_heading, qn(W, "basedOn"))
        based_on.set(qn(W, "val"), "Normal")
        alignment = toc_ppr.find("w:jc", NS)
        if alignment is None:
            alignment = ET.SubElement(toc_ppr, qn(W, "jc"))
        alignment.set(qn(W, "val"), "center")
        toc_rpr = toc_heading.find("w:rPr", NS)
        if toc_rpr is None:
            toc_rpr = ET.SubElement(toc_heading, qn(W, "rPr"))
        _set_font(toc_rpr, bold=True)
    for level in range(1, 4):
        _add_title_style(styles, f"TOC{level}", "left")
    _set_toc_style_indents(styles)
    _add_title_style(styles, "TitleCentered", "center")
    _add_title_style(styles, "TitleRight", "right")
    _add_title_style(styles, "TitleDetails", "left")
    return ET.tostring(styles, encoding="utf-8", xml_declaration=True)


def _new_id(relationships: ET.Element) -> str:
    used = {
        int(match.group(1))
        for relation in relationships.findall("pr:Relationship", NS)
        if (match := re.fullmatch(r"rId(\d+)", relation.get("Id", "")))
    }
    candidate = 1
    while candidate in used:
        candidate += 1
    return f"rId{candidate}"


def _add_relationship(
    relationships: ET.Element, relation_type: str, target: str
) -> str:
    relation_id = _new_id(relationships)
    ET.SubElement(
        relationships,
        qn(PR, "Relationship"),
        {"Id": relation_id, "Type": relation_type, "Target": target},
    )
    return relation_id


def _make_page_number_part(part_name: str) -> bytes:
    root = ET.Element(qn(W, part_name))
    paragraph = ET.SubElement(root, qn(W, "p"))
    properties = ET.SubElement(paragraph, qn(W, "pPr"))
    ET.SubElement(properties, qn(W, "jc"), {qn(W, "val"): "right"})
    run = ET.SubElement(paragraph, qn(W, "r"))
    _set_font(ET.SubElement(run, qn(W, "rPr")))
    ET.SubElement(run, qn(W, "fldChar"), {qn(W, "fldCharType"): "begin"})
    instruction_run = ET.SubElement(paragraph, qn(W, "r"))
    _set_font(ET.SubElement(instruction_run, qn(W, "rPr")))
    instruction = ET.SubElement(instruction_run, qn(W, "instrText"))
    instruction.set(qn(XML, "space"), "preserve")
    instruction.text = " PAGE "
    end_run = ET.SubElement(paragraph, qn(W, "r"))
    _set_font(ET.SubElement(end_run, qn(W, "rPr")))
    ET.SubElement(end_run, qn(W, "fldChar"), {qn(W, "fldCharType"): "end"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _configure_document_parts(parts: dict[str, bytes]) -> None:
    document = ET.fromstring(parts["word/document.xml"])
    section = document.find(".//w:sectPr", NS)
    if section is None:
        section = ET.SubElement(document.find("w:body", NS), qn(W, "sectPr"))

    page_size = section.find("w:pgSz", NS)
    if page_size is None:
        page_size = ET.SubElement(section, qn(W, "pgSz"))
    page_size.attrib.update({qn(W, "w"): "11906", qn(W, "h"): "16838"})
    margins = section.find("w:pgMar", NS)
    if margins is None:
        margins = ET.SubElement(section, qn(W, "pgMar"))
    margins.attrib.update(
        {
            qn(W, "top"): "1134",
            qn(W, "right"): "567",
            qn(W, "bottom"): "1134",
            qn(W, "left"): "1417",
            qn(W, "header"): "567",
            qn(W, "footer"): "567",
            qn(W, "gutter"): "0",
        }
    )
    for existing in section.findall("w:headerReference", NS):
        section.remove(existing)

    relationships = ET.fromstring(parts["word/_rels/document.xml.rels"])
    header_target = "headerKPI.xml"
    first_header_target = "headerKPI-first.xml"
    header_rel = _add_relationship(
        relationships,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header",
        header_target,
    )
    first_header_rel = _add_relationship(
        relationships,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header",
        first_header_target,
    )
    for index, (reference_type, relation_id) in enumerate(
        (
        ("default", header_rel),
        ("first", first_header_rel),
        )
    ):
        header_reference = ET.Element(
            qn(W, "headerReference"),
            {qn(W, "type"): reference_type, qn(R, "id"): relation_id},
        )
        section.insert(index, header_reference)
    if section.find("w:titlePg", NS) is None:
        ET.SubElement(section, qn(W, "titlePg"))

    content_types = ET.fromstring(parts["[Content_Types].xml"])
    for target in (header_target, first_header_target):
        ET.SubElement(
            content_types,
            qn(CT, "Override"),
            {
                "PartName": f"/word/{target}",
                "ContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml",
            },
        )
    parts["word/headerKPI.xml"] = _make_page_number_part("hdr")
    parts["word/headerKPI-first.xml"] = ET.tostring(
        ET.Element(qn(W, "hdr")), encoding="utf-8", xml_declaration=True
    )
    parts["word/document.xml"] = ET.tostring(
        document, encoding="utf-8", xml_declaration=True
    )
    parts["word/_rels/document.xml.rels"] = _serialize_xml(relationships, PR)
    parts["[Content_Types].xml"] = _serialize_xml(content_types, CT)

    settings = ET.fromstring(parts["word/settings.xml"])
    update_fields = settings.find("w:updateFields", NS)
    if update_fields is None:
        update_fields = ET.SubElement(settings, qn(W, "updateFields"))
    update_fields.set(qn(W, "val"), "true")
    parts["word/settings.xml"] = ET.tostring(
        settings, encoding="utf-8", xml_declaration=True
    )


def create_template(force: bool = False) -> Path:
    pandoc_version()
    if DEFAULT_TEMPLATE.exists() and not force:
        raise FileExistsError(
            f"{DEFAULT_TEMPLATE} already exists; use --force to replace it."
        )
    required = [
        ROOT / "00_tytul.md",
        ROOT / "00_deklaraciya.md",
        ROOT / "00_zavdannya.md",
    ]
    missing = [path for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Cannot create template; missing: {', '.join(map(str, missing))}")

    title = required[0].read_text(encoding="utf-8")
    title = re.sub(r"(?m)^# ТИТУЛЬНА СТОРІНКА\s*\n+", "", title, count=1)
    front_matter = (
        title.rstrip()
        + "\n\n\\newpage\n\n"
        + required[1].read_text(encoding="utf-8").strip()
        + "\n\n\\newpage\n\n"
        + required[2].read_text(encoding="utf-8").strip()
        + "\n"
    )

    DEFAULT_TEMPLATE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kpi-docx-template-") as directory:
        temp = Path(directory)
        reference = temp / "reference.docx"
        generated = temp / "front-matter.docx"
        reference_data = subprocess.run(
            ["pandoc", "--print-default-data-file", "reference.docx"],
            check=True,
            capture_output=True,
        ).stdout
        reference.write_bytes(reference_data)
        _rewrite_docx(
            reference,
            temp / "reference-styled.docx",
            {"word/styles.xml": _configure_styles(_read_docx_part(reference, "word/styles.xml"))},
        )
        styled_reference = temp / "reference-styled.docx"
        source = temp / "front-matter.md"
        source.write_text(front_matter, encoding="utf-8")
        run_pandoc(
            [
                "--from=markdown+raw_html+fenced_divs",
                "--to=docx",
                f"--reference-doc={styled_reference}",
                "--metadata=lang:uk-UA",
                str(source),
                "--output",
                str(generated),
            ]
        )
        _rewrite_docx(
            generated,
            DEFAULT_TEMPLATE,
            {
                "word/styles.xml": _configure_styles(
                    _read_docx_part(generated, "word/styles.xml")
                )
            },
            configure_document=True,
        )
    print(f"Created fixed front-matter template: {DEFAULT_TEMPLATE}")
    return DEFAULT_TEMPLATE


def _read_docx_part(path: Path, part_name: str) -> bytes:
    with zipfile.ZipFile(path) as archive:
        return archive.read(part_name)


def _rewrite_docx(
    source: Path,
    destination: Path,
    replacements: dict[str, bytes],
    configure_document: bool = False,
) -> None:
    with zipfile.ZipFile(source, "r") as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts.update(replacements)
    if configure_document:
        _configure_document_parts(parts)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)


def _resolve_sources(arguments: list[str]) -> list[Path]:
    if arguments:
        paths = [Path(argument).expanduser().resolve() for argument in arguments]
    else:
        paths = [ROOT / name for name in DEFAULT_BODY_NAMES]
    absent = [path for path in paths if not path.is_file()]
    if absent:
        raise FileNotFoundError(f"Markdown input not found: {', '.join(map(str, absent))}")
    skipped = [path for path in paths if path.name in STATIC_SOURCE_NAMES]
    if skipped:
        print(
            "Ignoring fixed front-matter source(s): "
            + ", ".join(path.name for path in skipped),
            file=sys.stderr,
        )
    return [path for path in paths if path.name not in STATIC_SOURCE_NAMES]


MERMAID_FENCE = re.compile(r"(?ms)^```mermaid\s*\n(.*?)^```\s*$")
MATH_FENCE = re.compile(r"(?ms)^```math\s*\n(.*?)^```\s*$")
IMAGE_LINK = re.compile(r"(!\[[^\]]*\]\()([^)]+)(\))")
FENCED_CODE_BLOCK = re.compile(r"(?ms)^(`{3,}|~{3,})[^\n]*\n.*?^\1\s*$")
INLINE_CODE_SPAN = re.compile(r"(`+)(.*?)\1")
NUMERIC_CITATION = re.compile(
    r"\[(\d+(?:\s*(?:,\s*\d+|\s*[-–—]\s*\d+))*)\](?!\s*(?:\(|\[|:))"
)
SEMANTIC_CITATION = re.compile(r"@ref:([a-z0-9]+(?:-[a-z0-9]+)*)")
WORKLOAD_LINE = re.compile(r"(?m)^(\*\*Обсяг роботи:\*\*)[ \t]*.*$")
PIPE_TABLE_SEPARATOR = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
)
APPENDIX_HEADING = re.compile(
    r"(?mi)^#{1,4}\s*ДОДАТОК\s+([А-ЯІЇЄҐ])(?:[.\s]|$)"
)
SOURCE_ENTRY = re.compile(r"^\s*(?:[-*]\s+)?\d+\.\s+")
SEMANTIC_SOURCE_ENTRY = re.compile(
    r"(?m)^([ \t]*)(?:[-*][ \t]+)?(\d+)\.\s+"
    r"\[@ref:([a-z0-9]+(?:-[a-z0-9]+)*)\]\s+(.*)$"
)


def _without_code(markdown: str) -> tuple[str, dict[str, str]]:
    protected: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        token = f"\x00CODE{len(protected)}\x00"
        protected[token] = match.group(0)
        return token

    markdown = FENCED_CODE_BLOCK.sub(protect, markdown)
    markdown = INLINE_CODE_SPAN.sub(protect, markdown)
    return markdown, protected


def _with_code(markdown: str, protected: dict[str, str]) -> str:
    for token, code in protected.items():
        markdown = markdown.replace(token, code)
    return markdown


def _expand_numeric_citation(match: re.Match[str]) -> list[int]:
    references: list[int] = []
    for item in match.group(1).split(","):
        range_match = re.fullmatch(r"\s*(\d+)\s*(?:[-–—]\s*(\d+))?\s*", item)
        if range_match is None:
            raise ValueError(f"Invalid numeric citation: {match.group(0)}")
        start = int(range_match.group(1))
        end = int(range_match.group(2) or start)
        if end < start:
            raise ValueError(f"Descending numeric citation range: {match.group(0)}")
        references.extend(range(start, end + 1))
    return references


def _convert_semantic_references(sources: list[Path]) -> dict[Path, str]:
    """Render semantic citations and order bibliography entries by first citation."""
    contents = {source: source.read_text(encoding="utf-8") for source in sources}
    bibliography_source = next(
        (source for source in sources if source.name == "08_spysok_dzherel.md"),
        ROOT / "08_spysok_dzherel.md",
    )
    bibliography = contents.get(
        bibliography_source,
        bibliography_source.read_text(encoding="utf-8")
        if bibliography_source.is_file()
        else "",
    )
    source_entries = list(SEMANTIC_SOURCE_ENTRY.finditer(bibliography))
    entries = {match.group(3): match for match in source_entries}
    if not entries:
        if any(SEMANTIC_CITATION.search(text) for text in contents.values()):
            raise ValueError(
                f"No semantic bibliography entries found in {bibliography_source}."
            )
        return contents
    if len(entries) != len(source_entries):
        raise ValueError(f"Duplicate semantic reference keys in {bibliography_source}.")

    numbers_by_key = {
        match.group(3): int(match.group(2)) for match in source_entries
    }
    if set(numbers_by_key.values()) != set(range(1, len(source_entries) + 1)):
        raise ValueError(
            f"{bibliography_source} must number its sources consecutively from 1."
        )
    citation_order: list[str] = []
    rendered: dict[Path, str] = {}

    for source, original in contents.items():
        if source == bibliography_source:
            continue
        text, protected = _without_code(original)

        def replace_citation(match: re.Match[str]) -> str:
            keys: list[str] = []
            for number in _expand_numeric_citation(match):
                if number not in numbers_by_key.values():
                    raise ValueError(
                        f"No bibliography entry for citation {number} in {source}."
                    )
                key = next(
                    (
                        candidate
                        for candidate, source_number in numbers_by_key.items()
                        if source_number == number
                    ),
                    None,
                )
                if key is None:
                    raise ValueError(
                        f"No bibliography entry for citation {number} in {source}."
                    )
                if key not in citation_order:
                    citation_order.append(key)
                keys.append(key)
            return "[" + ", ".join(f"@ref:{key}" for key in keys) + "]"

        def remember_semantic(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in entries:
                raise ValueError(f"Unknown reference key {key!r} in {source}.")
            if key not in citation_order:
                citation_order.append(key)
            return match.group(0)

        text = NUMERIC_CITATION.sub(replace_citation, text)
        text = SEMANTIC_CITATION.sub(remember_semantic, text)
        rendered[source] = _with_code(text, protected)

    ordered_keys = citation_order + [
        key for key in entries if key not in citation_order
    ]
    number_by_key = {
        key: number for number, key in enumerate(ordered_keys, start=1)
    }

    def render_semantic(match: re.Match[str]) -> str:
        return str(number_by_key[match.group(1)])

    for source, text in rendered.items():
        text, protected = _without_code(text)
        text = SEMANTIC_CITATION.sub(render_semantic, text)
        rendered[source] = _with_code(text, protected)

    if bibliography_source in contents:
        lines_by_key = {
            match.group(3): f"{number_by_key[match.group(3)]}. "
            f"{match.group(4)}"
            for match in source_entries
        }
        rendered[bibliography_source] = (
            bibliography[: source_entries[0].start()]
            + "\n".join(lines_by_key[key] for key in ordered_keys)
            + bibliography[source_entries[-1].end() :]
        )
    return rendered


def _count_document_statistics(sources: list[Path]) -> dict[str, int]:
    statistics = {
        "figures": 0,
        "tables": 0,
        "appendices": 0,
        "sources": 0,
        "pages": 0,
    }
    appendix_letters: set[str] = set()
    for source in sources:
        markdown = source.read_text(encoding="utf-8")
        mermaid_count = len(MERMAID_FENCE.findall(markdown))
        content = FENCED_CODE_BLOCK.sub("", markdown)
        statistics["figures"] += (
            mermaid_count
            + len(IMAGE_LINK.findall(content))
            + len(re.findall(r"(?i)<img\b", content))
        )
        statistics["tables"] += sum(
            bool(PIPE_TABLE_SEPARATOR.match(line)) for line in content.splitlines()
        ) + len(re.findall(r"(?i)<table\b", content))
        appendix_letters.update(APPENDIX_HEADING.findall(content))

        if source.name == "08_spysok_dzherel.md" or re.search(
            r"(?mi)^#{1,4}\s*СПИСОК ВИКОРИСТАНИХ ДЖЕРЕЛ\b", content
        ):
            statistics["sources"] += sum(
                bool(SOURCE_ENTRY.match(line)) for line in content.splitlines()
            )

    statistics["appendices"] = len(appendix_letters)
    return statistics


def _count_with_ukrainian_noun(
    count: int, forms: tuple[str, str, str]
) -> str:
    last_two = count % 100
    last_digit = count % 10
    if 11 <= last_two <= 14:
        noun = forms[2]
    elif last_digit == 1:
        noun = forms[0]
    elif 2 <= last_digit <= 4:
        noun = forms[1]
    else:
        noun = forms[2]
    return f"{count} {noun}"


def _format_workload(statistics: dict[str, int]) -> str:
    return ", ".join(
        (
            _count_with_ukrainian_noun(
                statistics["pages"], ("сторінка", "сторінки", "сторінок")
            ),
            _count_with_ukrainian_noun(
                statistics["figures"], ("рисунок", "рисунки", "рисунків")
            ),
            _count_with_ukrainian_noun(
                statistics["tables"], ("таблиця", "таблиці", "таблиць")
            ),
            _count_with_ukrainian_noun(
                statistics["appendices"], ("додаток", "додатки", "додатків")
            ),
            _count_with_ukrainian_noun(
                statistics["sources"], ("джерело", "джерела", "джерел")
            ),
        )
    ) + "."


def _replace_workload_line(markdown: str, statistics: dict[str, int]) -> str:
    updated, replacements = WORKLOAD_LINE.subn(
        lambda match: f"{match.group(1)} {_format_workload(statistics)}",
        markdown,
    )
    if replacements != 1:
        raise RuntimeError(
            "Expected exactly one '**Обсяг роботи:**' line in 00_referat.md."
        )
    return updated


def _previous_page_count(markdown: str) -> int:
    match = re.search(
        r"(?m)^\*\*Обсяг роботи:\*\*\s*(\d+)\s+сторін", markdown
    )
    if match is None:
        raise RuntimeError("Could not read the previous page count from 00_referat.md.")
    return int(match.group(1))


def _update_docx_workload(docx: Path, statistics: dict[str, int]) -> None:
    document_part = "word/document.xml"
    with zipfile.ZipFile(docx, "r") as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    document = ET.fromstring(parts[document_part])
    matching_paragraphs = [
        paragraph
        for paragraph in document.findall(".//w:p", NS)
        if "Обсяг роботи:"
        in "".join(node.text or "" for node in paragraph.findall(".//w:t", NS))
    ]
    if len(matching_paragraphs) != 1:
        raise RuntimeError(
            "Expected exactly one workload paragraph in the generated DOCX."
        )

    text_nodes = matching_paragraphs[0].findall(".//w:t", NS)
    label_node = next(
        (
            index
            for index, node in enumerate(text_nodes)
            if "Обсяг роботи:" in (node.text or "")
        ),
        None,
    )
    if label_node is None or label_node + 1 >= len(text_nodes):
        raise RuntimeError("Could not locate the workload value in the generated DOCX.")
    value_node = text_nodes[label_node + 1]
    value_node.text = f" {_format_workload(statistics)}"
    value_node.set(qn(XML, "space"), "preserve")
    for node in text_nodes[label_node + 2:]:
        node.text = ""

    parts[document_part] = ET.tostring(
        document, encoding="utf-8", xml_declaration=True
    )
    updated = docx.with_name(f".{docx.stem}.stats.docx")
    try:
        _rewrite_docx(docx, updated, {document_part: parts[document_part]})
        updated.replace(docx)
    finally:
        updated.unlink(missing_ok=True)


def _persist_workload_markdown(
    source: Path, original: str, statistics: dict[str, int]
) -> None:
    if source.read_text(encoding="utf-8") != original:
        raise RuntimeError(
            f"{source} changed during the build; refusing to overwrite the edit."
        )
    updated = _replace_workload_line(original, statistics)
    if updated == original:
        return
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=source.parent,
        prefix=f".{source.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        temporary.write(updated)
        temporary_path = Path(temporary.name)
    try:
        temporary_path.chmod(source.stat().st_mode & 0o777)
        temporary_path.replace(source)
    finally:
        temporary_path.unlink(missing_ok=True)


def _mermaid_cache_key(source: str, renderer: str) -> str:
    digest = hashlib.sha256()
    components = (
        "mermaid-png-cache-v1",
        renderer,
        *MERMAID_RENDER_OPTIONS,
        source,
    )
    for component in components:
        digest.update(component.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _restore_cached_mermaid_image(cached: Path, destination: Path) -> bool:
    try:
        with cached.open("rb") as image_file:
            if image_file.read(8) != b"\x89PNG\r\n\x1a\n":
                return False
        shutil.copyfile(cached, destination)
    except FileNotFoundError:
        return False
    return True


def _store_cached_mermaid_image(image: Path, cached: Path) -> None:
    with tempfile.NamedTemporaryFile(
        dir=cached.parent, prefix=f".{cached.stem}.", suffix=".png", delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        shutil.copyfile(image, temporary_path)
        temporary_path.replace(cached)
    finally:
        temporary_path.unlink(missing_ok=True)


def _chapter_from_text(text: str, filename: str) -> str:
    heading = re.search(
        r"(?m)^#{1,4}\s+(?:РОЗДІЛ\s+)?(\d+)\.",
        text,
        flags=re.IGNORECASE,
    )
    if heading:
        return heading.group(1)
    heading = re.search(r"(?m)^#{1,4}\s+ДОДАТОК\s+([А-ЯІЇЄҐ])", text, flags=re.IGNORECASE)
    if heading:
        return heading.group(1)
    match = re.match(r"\d{2}_rozdil(\d+)", filename)
    if match:
        return match.group(1)
    match = re.search(r"dodatok_([a-z])", filename, flags=re.IGNORECASE)
    if match:
        return match.group(1).upper()
    return ""


def _render_mermaid(markdown_text: str, directory: Path, source_name: str) -> tuple[str, int]:
    mmdc = shutil.which("mmdc")
    renderer = str(Path(mmdc).resolve()) if mmdc else "npx:@mermaid-js/mermaid-cli"
    rendered = 0
    matches = list(MERMAID_FENCE.finditer(markdown_text))
    if not matches:
        return markdown_text, rendered
    chapter = _chapter_from_text(markdown_text, source_name)
    counter = 0

    mermaid_dir = directory / "images" / "mermaid"
    mermaid_dir.mkdir(parents=True, exist_ok=True)
    MERMAID_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    edits: list[tuple[int, int, str]] = []
    for index, match in enumerate(matches, start=1):
        source = mermaid_dir / f"{source_name}_mermaid_{index:02d}.mmd"
        image = mermaid_dir / f"{source_name}_mermaid_{index:02d}.png"
        diagram = match.group(1).strip() + "\n"
        digest = _mermaid_cache_key(diagram, renderer)
        cached_image = MERMAID_CACHE_DIR / f"{digest}.png"
        if _restore_cached_mermaid_image(cached_image, image):
            print(f"Using cached Mermaid render {digest[:12]} for {source_name} #{index}")
        else:
            source.write_text(diagram, encoding="utf-8")
            render_args = [
                "-i",
                str(source),
                "-o",
                str(image),
                *MERMAID_RENDER_OPTIONS,
            ]
            if mmdc:
                command = [mmdc, *render_args]
            else:
                command = [
                    "npx",
                    "--yes",
                    "-p",
                    "@mermaid-js/mermaid-cli",
                    "mmdc",
                    *render_args,
                ]
            subprocess.run(command, check=True, timeout=180)
            if not image.is_file():
                raise RuntimeError(f"Mermaid did not create PNG: {image}")
            with image.open("rb") as image_file:
                if image_file.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise RuntimeError(f"Mermaid created an invalid PNG: {image}")
            _store_cached_mermaid_image(image, cached_image)
        counter += 1
        mermaid_number_overrides = {
            ("04_rozdil3", 1): 4,
        }
        override = mermaid_number_overrides.get((source_name, index))
        label_number = override if override is not None else counter
        label = f"{chapter}.{label_number}" if chapter else str(label_number)
        preceding = markdown_text[max(0, match.start() - 800):match.start()]
        heading_matches = re.findall(r"(?m)^#{1,4}\s+(.+)$", preceding)
        heading = heading_matches[-1].strip() if heading_matches else ""
        heading_lower = heading.lower()
        mermaid_captions = {
            ("03_rozdil2", 1): "Структурна схема тестового комплексу і антенних елементів",
            ("04_rozdil3", 1): "Схема колінеарної антенної конструкції",
            ("04_rozdil3", 2): "Тракт передавання контрольного пакета і телеметрії",
            ("04_rozdil3", 3): "Алгоритм формування цифрової моделі фільтрації",
            ("04_rozdil3", 4): "Схема колінеарної антенної конструкції",
            ("05_rozdil4", 1): "Структурна схема тестового стенду і радіотракту",
            ("05_rozdil4", 2): "Модульна архітектура програмної обробки тестової серії",
            ("05_rozdil4", 3): "Алгоритм пошуку преамбули та декодування пакета",
            ("05_rozdil4", 4): "Схема перевірки частотних діапазонів",
            ("13_dodatok_e_software_ui", 1): "Алгоритм роботи кастомної клавіатури",
            ("13_dodatok_e_software_ui", 2): "Модульна архітектура програмного забезпечення",
            ("13_dodatok_e_software_ui", 3): "Сценарії використання оператором",
            ("13_dodatok_e_software_ui", 4): "Алгоритм запуску і зупинки програми",
            ("13_dodatok_e_software_ui", 5): "Стани приймального програмного комплексу",
            ("13_dodatok_e_software_ui", 6): "Алгоритм спектральної обробки",
            ("13_dodatok_e_software_ui", 7): "Алгоритм двоканального фазового пеленгування",
        }
        description = mermaid_captions.get((source_name, index))
        if description:
            pass
        elif "пеленг" in heading_lower:
            description = "Алгоритм двоканального фазового пеленгування"
        elif "фільтр" in heading_lower or "смугов" in heading_lower:
            description = "Процес цифрової смугової фільтрації"
        elif "антен" in heading_lower:
            description = "Порівняльна схема антенних конструкцій"
        elif "частот" in heading_lower:
            description = "Схема перевірки частотних діапазонів"
        elif "програм" in heading_lower or "архітектур" in heading_lower:
            description = "Схема модульної архітектури програмного забезпечення"
        elif "пакет" in heading_lower or "обробк" in heading_lower:
            description = "Схема обробки прийнятого радіопакета"
        elif "прототип" in heading_lower or "тестов" in heading_lower:
            description = "Схема тестового комплексу і потоків даних"
        elif heading:
            description = f"Схема до підрозділу «{heading}»"
        else:
            description = "Схема радіотехнічного процесу"
        caption = f"Рис. {label} — {description}"
        replacement = (
            f"![{caption}]({image.resolve().as_posix()})"
            f"\n\n"
        )
        edits.append((match.start(), match.end(), replacement))
        rendered += 1
    for start, end, replacement in reversed(edits):
        markdown_text = markdown_text[:start] + replacement + markdown_text[end:]
    return markdown_text, rendered


def _prepare_markdown_sources(
    sources: list[Path],
    directory: Path,
    statistics: dict[str, int] | None = None,
) -> list[Path]:
    prepared: list[Path] = []
    image_counters: dict[str, int] = {}
    reference_texts = _convert_semantic_references(sources)
    for source in sources:
        text = reference_texts[source]
        if statistics is not None and source.name == "00_referat.md":
            text = _replace_workload_line(text, statistics)
        text = re.sub(r"(?m)^-{3,}\s*$", "", text)
        text, _ = _render_mermaid(text, directory, source.stem)

        text = MATH_FENCE.sub(
            lambda match: "$$\n" + match.group(1).strip() + "\n$$",
            text,
        )

        chapter = _chapter_from_text(text, source.name)
        counter = image_counters.get(chapter, 0)

        def replace_figure(match: re.Match[str]) -> str:
            nonlocal counter
            alt_text = match.group(2)
            alt_text = alt_text.strip()
            normalized = re.sub(
                r"^Рисунок\s+",
                "Рис. ",
                alt_text,
                flags=re.IGNORECASE,
            )
            explicit = re.match(r"^Рис\.\s*(\d+(?:\.\d+)?|[А-ЯІЇЄҐ]\.\d+)\s*[—–-]\s*(.+)$", normalized)
            if explicit:
                normalized = f"Рис. {explicit.group(1)} — {explicit.group(2).strip()}"
            else:
                counter += 1
                label = f"{chapter}.{counter}" if chapter else str(counter)
                image_path = match.group(3)
                filename = Path(image_path).name
                if "listing" in filename and "signal_filtering" in filename:
                    title = "Графік лістингу"
                elif "listing" in filename and "output" in filename:
                    title = "Результат виконання лістингу"
                elif normalized.lower().startswith("схема"):
                    title = "Схема"
                else:
                    title = normalized or "Назва рисунка"
                    title = re.sub(
                        r"^(Графік|Результат виконання)\s+",
                        "",
                        title,
                        flags=re.IGNORECASE,
                    )
                normalized = f"Рис. {label} — {title}"
            image_counters[chapter] = counter
            image_path = match.group(3)
            resolved = Path(image_path).expanduser()
            if not resolved.is_absolute():
                resolved = (directory / resolved).resolve()
            image_markdown = f"![{normalized}]({resolved.as_posix()})"
            return image_markdown

        text = re.sub(r"(!\[([^\]]*)\]\()([^)]+)(\))", replace_figure, text)

        destination = directory / source.name
        destination.write_text(text, encoding="utf-8")
        prepared.append(destination)

    source_images = ROOT / "images"
    destination_images = directory / "images"
    if source_images.is_dir():
        shutil.copytree(source_images, destination_images, dirs_exist_ok=True)
    source_mermaid = ROOT / "mermaid"
    destination_mermaid = directory / "mermaid"
    if source_mermaid.is_dir():
        shutil.copytree(source_mermaid, destination_mermaid, dirs_exist_ok=True)
    return prepared


def _copy_relationship_parts(
    source_parts: dict[str, bytes],
    destination_parts: dict[str, bytes],
    source_rels: ET.Element,
    destination_rels: ET.Element,
) -> dict[str, str]:
    mappings: dict[str, str] = {}
    content_types = ET.fromstring(destination_parts["[Content_Types].xml"])
    source_content_types = ET.fromstring(source_parts["[Content_Types].xml"])
    defaults = {
        item.get("Extension", "").lower()
        for item in content_types.findall("ct:Default", NS)
    }
    for relation in source_rels.findall("pr:Relationship", NS):
        old_id = relation.get("Id", "")
        target = relation.get("Target", "")
        relation_type = relation.get("Type", "")
        if relation.get("TargetMode") == "External":
            new_id = _add_relationship(destination_rels, relation_type, target)
            destination_rels[-1].set("TargetMode", "External")
            mappings[old_id] = new_id
            continue

        source_path = PurePosixPath("word") / PurePosixPath(target)
        source_name = str(source_path)
        if source_name not in source_parts:
            raise RuntimeError(f"Missing DOCX relationship target: {source_name}")
        destination_name = source_name
        existing = destination_parts.get(destination_name)
        if existing is not None and existing != source_parts[source_name]:
            path = PurePosixPath(destination_name)
            suffix = path.suffix
            stem = path.stem
            index = 1
            while f"{path.parent}/{stem}_merged_{index}{suffix}" in destination_parts:
                index += 1
            destination_name = f"{path.parent}/{stem}_merged_{index}{suffix}"
        destination_parts[destination_name] = source_parts[source_name]
        new_target = os.path.relpath(
            destination_name, start="word"
        ).replace(os.sep, "/")
        new_id = _add_relationship(destination_rels, relation_type, new_target)
        mappings[old_id] = new_id

        extension = PurePosixPath(destination_name).suffix.lstrip(".").lower()
        if extension and extension not in defaults:
            source_default = next(
                (
                    item
                    for item in source_content_types.findall("ct:Default", NS)
                    if item.get("Extension", "").lower() == extension
                ),
                None,
            )
            if source_default is not None:
                ET.SubElement(
                    content_types,
                    qn(CT, "Default"),
                    {
                        "Extension": source_default.get("Extension", extension),
                        "ContentType": source_default.get("ContentType", "application/octet-stream"),
                    },
                )
                defaults.add(extension)
    destination_parts["[Content_Types].xml"] = _serialize_xml(content_types, CT)
    return mappings


def _append_docx_body(
    destination_parts: dict[str, bytes],
    source_path: Path,
) -> None:
    with zipfile.ZipFile(source_path, "r") as archive:
        source_parts = {name: archive.read(name) for name in archive.namelist()}
    destination_document = ET.fromstring(destination_parts["word/document.xml"])
    source_document = ET.fromstring(source_parts["word/document.xml"])
    destination_body = destination_document.find("w:body", NS)
    source_body = source_document.find("w:body", NS)
    if destination_body is None or source_body is None:
        raise RuntimeError("Invalid DOCX: document body is missing.")

    destination_rels = ET.fromstring(
        destination_parts["word/_rels/document.xml.rels"]
    )
    source_rels = ET.fromstring(source_parts["word/_rels/document.xml.rels"])
    relation_map = _copy_relationship_parts(
        source_parts, destination_parts, source_rels, destination_rels
    )
    destination_parts["word/_rels/document.xml.rels"] = _serialize_xml(
        destination_rels, PR
    )

    destination_section = destination_body.find("w:sectPr", NS)
    if destination_section is None:
        raise RuntimeError("Invalid DOCX: template section properties are missing.")
    destination_body.remove(destination_section)

    for element in list(source_body):
        if element.tag == qn(W, "sectPr"):
            continue
        for node in element.iter():
            for attribute in (qn(R, "id"), qn(R, "embed"), qn(R, "link")):
                old_id = node.get(attribute)
                if old_id in relation_map:
                    node.set(attribute, relation_map[old_id])
        destination_body.append(element)
    destination_body.append(destination_section)

    destination_parts["word/document.xml"] = ET.tostring(
        destination_document, encoding="utf-8", xml_declaration=True
    )


def _localize_toc_heading(parts: dict[str, bytes]) -> None:
    document = ET.fromstring(parts["word/document.xml"])
    for paragraph in document.findall(".//w:sdtContent/w:p", NS):
        style = paragraph.find("w:pPr/w:pStyle", NS)
        if style is None or style.get(qn(W, "val")) != "TOCHeading":
            continue
        texts = paragraph.findall(".//w:t", NS)
        if texts:
            texts[0].text = "ЗМІСТ"
            for text in texts[1:]:
                text.text = ""
    parts["word/document.xml"] = ET.tostring(
        document, encoding="utf-8", xml_declaration=True
    )


def _exclude_front_matter_from_toc(parts: dict[str, bytes]) -> None:
    document = ET.fromstring(parts["word/document.xml"])
    declaration = "ДЕКЛАРАЦІЯ ПРО ДОТРИМАННЯ АКАДЕМІЧНОЇ ДОБРОЧЕСНОСТІ"
    excluded_headings = {
        declaration,
        "РЕФЕРАТ",
        "Анотація",
        "Abstract",
    }
    found_declaration = False
    for paragraph in document.findall("./w:body/w:p", NS):
        text = "".join(node.text or "" for node in paragraph.findall(".//w:t", NS))
        heading = text.strip()
        if heading not in excluded_headings:
            continue
        if heading == declaration:
            found_declaration = True
        properties = paragraph.find("w:pPr", NS)
        if properties is None:
            properties = ET.Element(qn(W, "pPr"))
            paragraph.insert(0, properties)
        outline_level = properties.find("w:outlineLvl", NS)
        if outline_level is None:
            outline_level = ET.SubElement(properties, qn(W, "outlineLvl"))
        outline_level.set(qn(W, "val"), "9")
    if not found_declaration:
        raise RuntimeError("Could not find the academic-integrity declaration in the document.")
    parts["word/document.xml"] = ET.tostring(
        document, encoding="utf-8", xml_declaration=True
    )


def _move_toc_before_abbreviations(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    document = ET.fromstring(parts["word/document.xml"])
    body = document.find("w:body", NS)
    if body is None:
        raise RuntimeError("Invalid DOCX: document body is missing.")
    toc = next(
        (
            element
            for element in body.findall("w:sdt", NS)
            if element.find(".//w:docPartGallery[@w:val='Table of Contents']", NS)
            is not None
        ),
        None,
    )
    if toc is None:
        raise RuntimeError("Pandoc did not generate the requested table of contents.")

    heading_indexes = []
    abbreviations_index = None
    for index, element in enumerate(list(body)):
        style = element.find("w:pPr/w:pStyle", NS)
        if style is not None and style.get(qn(W, "val")) == "Heading1":
            heading_indexes.append(index)
            text = "".join(node.text or "" for node in element.findall(".//w:t", NS))
            if text.strip() == "ПЕРЕЛІК УМОВНИХ СКОРОЧЕНЬ":
                abbreviations_index = index
    if abbreviations_index is None:
        if len(heading_indexes) < 2:
            return
        abbreviations_index = heading_indexes[1]

    toc_index = list(body).index(toc)
    if toc_index < abbreviations_index:
        abbreviations_index -= 1
    if list(body).index(toc) == abbreviations_index:
        return

    body.remove(toc)
    toc_heading = next(
        (
            paragraph
            for paragraph in toc.findall(".//w:sdtContent/w:p", NS)
            if (
                (style := paragraph.find("w:pPr/w:pStyle", NS)) is not None
                and style.get(qn(W, "val")) == "TOCHeading"
            )
        ),
        None,
    )
    if toc_heading is not None:
        properties = toc_heading.find("w:pPr", NS)
        if properties is None:
            properties = ET.SubElement(toc_heading, qn(W, "pPr"))
        page_break = properties.find("w:pageBreakBefore", NS)
        if page_break is None:
            ET.SubElement(properties, qn(W, "pageBreakBefore"))
    body.insert(abbreviations_index, toc)
    parts["word/document.xml"] = ET.tostring(
        document, encoding="utf-8", xml_declaration=True
    )
    updated = path.with_name(f".{path.stem}.updated{path.suffix}")
    try:
        _rewrite_docx(path, updated, {"word/document.xml": parts["word/document.xml"]})
        updated.replace(path)
    finally:
        updated.unlink(missing_ok=True)


def build_document(
    sources: list[Path],
    output: Path,
    template: Path,
    include_toc: bool = True,
) -> None:
    pandoc_version()
    if not template.is_file():
        raise FileNotFoundError(
            f"Template not found: {template}. Run build_docx.py --init-template first."
        )
    if not sources:
        raise ValueError("No Markdown files to convert.")
    if output.resolve() == template.resolve():
        raise ValueError("Output path must not overwrite the fixed template.")
    output.parent.mkdir(parents=True, exist_ok=True)

    referat_source = next(
        (source for source in sources if source.name == "00_referat.md"),
        None,
    )
    original_referat = (
        referat_source.read_text(encoding="utf-8")
        if referat_source is not None
        else None
    )
    statistics = (
        _count_document_statistics(sources)
        if referat_source is not None
        else None
    )
    if statistics is not None and original_referat is not None:
        statistics["pages"] = _previous_page_count(original_referat)

    with tempfile.TemporaryDirectory(prefix="kpi-markdown-docx-") as directory:
        temp = Path(directory)
        body_path = temp / "body.docx"
        prepared_sources = _prepare_markdown_sources(sources, temp, statistics)
        command = [
            "--from=markdown+raw_html+fenced_divs",
            "--to=docx",
            f"--reference-doc={template}",
            "--metadata=lang:uk-UA",
        ]
        if include_toc:
            command.extend(["--toc", "--toc-depth=3"])
        command.extend(str(path) for path in prepared_sources)
        command.extend(["--output", str(body_path)])
        run_pandoc(command)

        with zipfile.ZipFile(template, "r") as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        if include_toc:
            styles = ET.fromstring(parts["word/styles.xml"])
            _set_toc_style_indents(styles)
            parts["word/styles.xml"] = ET.tostring(
                styles, encoding="utf-8", xml_declaration=True
            )
        if include_toc and sources[0].name == "00_referat.md" and len(sources) > 1:
            _move_toc_before_abbreviations(body_path)
        format_docx_layout(body_path)
        _append_docx_body(
            parts,
            body_path,
        )
        if include_toc:
            _exclude_front_matter_from_toc(parts)
            _localize_toc_heading(parts)

        temporary_output = output.with_name(f".{output.stem}.tmp.docx")
        try:
            with zipfile.ZipFile(temporary_output, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in parts.items():
                    archive.writestr(name, data)
            if include_toc or statistics is not None:
                page_count = update_docx_toc(temporary_output)
                if statistics is not None:
                    stable_page_count = False
                    for _ in range(5):
                        statistics["pages"] = page_count
                        _update_docx_workload(temporary_output, statistics)
                        measured_pages = update_docx_toc(temporary_output)
                        if measured_pages == page_count:
                            stable_page_count = True
                            break
                        page_count = measured_pages
                    if not stable_page_count:
                        raise RuntimeError(
                            "Document page count did not stabilize after updating the abstract."
                        )
                    statistics["pages"] = page_count
                    if (
                        referat_source is not None
                        and original_referat is not None
                        and referat_source.read_text(encoding="utf-8")
                        != original_referat
                    ):
                        raise RuntimeError(
                            f"{referat_source} changed during the build; refusing to overwrite the edit."
                        )
            temporary_output.replace(output)
        finally:
            temporary_output.unlink(missing_ok=True)
    if (
        referat_source is not None
        and original_referat is not None
        and statistics is not None
    ):
        _persist_workload_markdown(referat_source, original_referat, statistics)
    print(f"Created {output}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert Markdown to DOCX with fixed KPI/DSTU front matter."
    )
    parser.add_argument("files", nargs="*", help="Markdown files, in document order")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=ROOT / "out" / "МД_Погорєлов.docx",
        help="output DOCX path (default: maga/out/МД_Погорєлов.docx)",
    )
    parser.add_argument(
        "--template",
        type=Path,
        default=DEFAULT_TEMPLATE,
        help="fixed front-matter DOCX template",
    )
    parser.add_argument(
        "--init-template",
        action="store_true",
        help="create the fixed front-matter template from the current title, declaration, and task",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="replace the template when used with --init-template",
    )
    parser.add_argument(
        "--no-toc",
        action="store_true",
        help="do not insert an automatically updating table of contents",
    )
    parser.add_argument(
        "--no-pdf",
        action="store_true",
        help="do not export a PDF with the same base name",
    )
    args = parser.parse_args()

    try:
        if args.init_template:
            if args.files:
                parser.error("--init-template cannot be used with Markdown input files.")
            create_template(force=args.force)
            return 0
        sources = _resolve_sources(args.files)
        build_document(
            sources=sources,
            output=args.output.expanduser().resolve(),
            template=args.template.expanduser().resolve(),
            include_toc=not args.no_toc,
        )
        if not args.no_pdf:
            output = args.output.expanduser().resolve()
            pdf = output.with_suffix(".pdf")
            export_pdf(output, pdf)
            print(f"Created {pdf}")
    except (
        FileNotFoundError,
        FileExistsError,
        RuntimeError,
        ValueError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
