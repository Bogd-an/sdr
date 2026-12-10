#!/usr/bin/env python3
"""Prepare a DOCX copy for the university plagiarism-check submission."""

from __future__ import annotations

import argparse
import io
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from posixpath import dirname, join, normpath


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_NAME = "МД_Погорєлов.docx"
DEFAULT_OUTPUT_NAME = "МД_плагізм_Погорєлов.docx"
LEGACY_SOURCE_NAME = "magisterska_dysertatsiia.docx"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": WORD_NS}
DOCUMENT_PART = "word/document.xml"
GRAPHIC_TAGS = {
    f"{{{WORD_NS}}}drawing",
    f"{{{WORD_NS}}}pict",
    f"{{{WORD_NS}}}object",
}
GRAPHIC_RELATIONSHIP_TYPES = {
    "/image",
    "/chart",
    "/diagramData",
    "/diagramLayout",
    "/diagramColors",
    "/diagramDrawing",
    "/oleObject",
    "/package",
    "/model3d",
}
REFERENCE_HEADINGS = (
    "СПИСОК ВИКОРИСТАНИХ ДЖЕРЕЛ",
    "СПИСОК ЛІТЕРАТУРИ",
)


def default_input_path() -> Path:
    candidates = (
        ROOT / "out" / DEFAULT_SOURCE_NAME,
        ROOT / "out" / LEGACY_SOURCE_NAME,
        ROOT / DEFAULT_SOURCE_NAME,
        ROOT / LEGACY_SOURCE_NAME,
    )
    return next((path for path in candidates if path.is_file()), candidates[0])


def default_output_path(source: Path) -> Path:
    if source.name in {DEFAULT_SOURCE_NAME, LEGACY_SOURCE_NAME}:
        return ROOT / "out" / DEFAULT_OUTPUT_NAME
    return ROOT / "out" / f"{source.stem}_plagizm.docx"


def register_namespaces(content: bytes) -> None:
    for _, (prefix, uri) in ET.iterparse(
        io.BytesIO(content), events=("start-ns",)
    ):
        if prefix != "xml" and not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)


def paragraph_text(paragraph: ET.Element) -> str:
    return " ".join(
        "".join(node.text or "" for node in paragraph.findall(".//w:t", NS)).split()
    ).upper()


def matches_heading(paragraph: ET.Element, headings: tuple[str, ...]) -> bool:
    text = paragraph_text(paragraph)
    if not text:
        return False
    text = re.sub(r"^\d+(?:\.\d+)*[.)]?\s+", "", text)
    return any(
        text == heading
        or (
            text.startswith(heading)
            and text[len(heading) : len(heading) + 1] in {" ", ":", ".", "-", "–", "—"}
        )
        for heading in headings
    )


def direct_paragraph_index(
    children: list[ET.Element], headings: tuple[str, ...], start: int = 0
) -> int | None:
    for index in range(start, len(children)):
        child = children[index]
        if child.tag == f"{{{WORD_NS}}}p" and matches_heading(child, headings):
            return index
    return None


def trim_document(content: bytes) -> bytes:
    register_namespaces(content)
    document = ET.fromstring(content)
    body = document.find("w:body", NS)
    if body is None:
        raise ValueError("The DOCX main document has no body.")

    children = list(body)
    start_index = direct_paragraph_index(children, ("ЗМІСТ",))
    if start_index is None:
        start_index = direct_paragraph_index(children, ("ВСТУП",))
    if start_index is None:
        raise ValueError('Could not find a "ЗМІСТ" or "ВСТУП" heading.')

    for child in children[:start_index]:
        body.remove(child)

    children = list(body)
    references_index = direct_paragraph_index(children, REFERENCE_HEADINGS)
    if references_index is None:
        raise ValueError(
            'Could not find a "СПИСОК ВИКОРИСТАНИХ ДЖЕРЕЛ" '
            'or "СПИСОК ЛІТЕРАТУРИ" heading.'
        )
    for child in children[references_index:]:
        if child.tag != f"{{{WORD_NS}}}sectPr":
            body.remove(child)

    return ET.tostring(document, encoding="utf-8", xml_declaration=True)


def clear_header_or_footer(content: bytes) -> bytes:
    register_namespaces(content)
    root = ET.fromstring(content)
    attributes = dict(root.attrib)
    root.clear()
    root.attrib.update(attributes)
    root.append(ET.Element(f"{{{WORD_NS}}}p"))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def remove_graphic_elements(content: bytes) -> bytes:
    register_namespaces(content)
    root = ET.fromstring(content)
    changed = False
    for parent in root.iter():
        for child in list(parent):
            if child.tag in GRAPHIC_TAGS:
                parent.remove(child)
                changed = True
    if not changed:
        return content
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def relationship_owner(relationship_part: str) -> str:
    if relationship_part == "_rels/.rels":
        return ""
    directory, filename = relationship_part.rsplit("/_rels/", 1)
    return f"{directory}/{filename.removesuffix('.rels')}"


def relationship_target(owner: str, target: str) -> str:
    if target.startswith("/"):
        return normpath(target.lstrip("/"))
    return normpath(f"{dirname(owner)}/{target}")


def remove_graphic_relationships(parts: dict[str, bytes]) -> set[str]:
    removed_targets: set[str] = set()
    for name in tuple(parts):
        if not name.endswith(".rels"):
            continue
        register_namespaces(parts[name])
        relationships = ET.fromstring(parts[name])
        changed = False
        owner = relationship_owner(name)
        for relationship in list(relationships):
            relation_type = relationship.get("Type", "")
            if not any(
                relation_type.endswith(suffix)
                for suffix in GRAPHIC_RELATIONSHIP_TYPES
            ):
                continue
            if relationship.get("TargetMode") != "External":
                target = relationship.get("Target")
                if target:
                    removed_targets.add(relationship_target(owner, target))
            relationships.remove(relationship)
            changed = True
        if changed:
            parts[name] = ET.tostring(
                relationships, encoding="utf-8", xml_declaration=True
            )
    return removed_targets


def remove_unreferenced_graphic_parts(
    parts: dict[str, bytes], graphic_targets: set[str]
) -> None:
    remaining_targets: set[str] = set()
    for name, content in parts.items():
        if not name.endswith(".rels"):
            continue
        relationships = ET.fromstring(content)
        owner = relationship_owner(name)
        for relationship in relationships:
            target = relationship.get("Target")
            if target and relationship.get("TargetMode") != "External":
                remaining_targets.add(relationship_target(owner, target))

    removed_parts = {
        target
        for target in graphic_targets
        if target in parts and target not in remaining_targets
    }
    for target in removed_parts:
        parts.pop(target, None)
        relationship_part = join(dirname(target), "_rels", f"{Path(target).name}.rels")
        parts.pop(relationship_part, None)

    if removed_parts and "[Content_Types].xml" in parts:
        register_namespaces(parts["[Content_Types].xml"])
        content_types = ET.fromstring(parts["[Content_Types].xml"])
        for child in list(content_types):
            part_name = child.get("PartName", "").lstrip("/")
            if part_name in removed_parts:
                content_types.remove(child)
        parts["[Content_Types].xml"] = ET.tostring(
            content_types, encoding="utf-8", xml_declaration=True
        )


def prepare_docx(source: Path, destination: Path) -> None:
    if source.resolve() == destination.resolve():
        raise ValueError("Input and output paths must be different.")
    if not source.is_file():
        raise FileNotFoundError(f"Input DOCX not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(source, "r") as archive:
        zip_info = {item.filename: item for item in archive.infolist()}
        parts = {name: archive.read(name) for name in archive.namelist()}
        comment = archive.comment
    if DOCUMENT_PART not in parts:
        raise ValueError(f"Input is not a valid DOCX: missing {DOCUMENT_PART}.")

    parts[DOCUMENT_PART] = trim_document(parts[DOCUMENT_PART])

    for name in tuple(parts):
        if not name.startswith("word/") or not name.endswith(".xml"):
            continue
        if "/_rels/" in name:
            continue
        if re.fullmatch(r"word/(?:header|footer)\d+\.xml", name):
            parts[name] = clear_header_or_footer(parts[name])
        else:
            parts[name] = remove_graphic_elements(parts[name])

    graphic_targets = remove_graphic_relationships(parts)
    remove_unreferenced_graphic_parts(parts, graphic_targets)

    with tempfile.NamedTemporaryFile(
        dir=destination.parent, suffix=".docx", delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with zipfile.ZipFile(temporary_path, "w") as archive:
            archive.comment = comment
            for name, data in parts.items():
                archive.writestr(zip_info.get(name, name), data)
        os.chmod(temporary_path, source.stat().st_mode & 0o777)
        temporary_path.replace(destination)
    finally:
        temporary_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create a text-focused DOCX copy for plagiarism-check submission."
    )
    parser.add_argument("input", nargs="?", type=Path, help="source DOCX")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help=(
            "destination DOCX (default for the thesis: "
            "maga/out/МД_плагізм_Погорєлов.docx)"
        ),
    )
    args = parser.parse_args()

    source = (
        args.input.expanduser().resolve()
        if args.input
        else default_input_path()
    )
    destination = (
        args.output.expanduser().resolve()
        if args.output
        else default_output_path(source)
    )
    try:
        prepare_docx(source, destination)
    except (
        OSError,
        RuntimeError,
        ValueError,
        ET.ParseError,
        zipfile.BadZipFile,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Created {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
