from __future__ import annotations

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "maga" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from build_docx import (  # noqa: E402
    _append_docx_body,
    _exclude_front_matter_from_toc,
    _move_toc_before_abbreviations,
    _set_toc_style_indents,
    qn,
)


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"


def _document_xml(*body_elements: ET.Element) -> bytes:
    document = ET.Element(qn(W, "document"))
    body = ET.SubElement(document, qn(W, "body"))
    body.extend(body_elements)
    return ET.tostring(document, encoding="utf-8", xml_declaration=True)


def _paragraph(text: str = "") -> ET.Element:
    paragraph = ET.Element(qn(W, "p"))
    run = ET.SubElement(paragraph, qn(W, "r"))
    if text:
        ET.SubElement(run, qn(W, "t")).text = text
    return paragraph


def _heading(text: str, style: str = "Heading1") -> ET.Element:
    paragraph = ET.Element(qn(W, "p"))
    properties = ET.SubElement(paragraph, qn(W, "pPr"))
    ET.SubElement(properties, qn(W, "pStyle"), {qn(W, "val"): style})
    run = ET.SubElement(paragraph, qn(W, "r"))
    ET.SubElement(run, qn(W, "t")).text = text
    return paragraph


def _toc() -> ET.Element:
    toc = ET.Element(qn(W, "sdt"))
    properties = ET.SubElement(toc, qn(W, "sdtPr"))
    ET.SubElement(
        properties,
        qn(W, "docPartObj"),
    )
    gallery = ET.SubElement(properties[-1], qn(W, "docPartGallery"))
    gallery.set(qn(W, "val"), "Table of Contents")
    content = ET.SubElement(toc, qn(W, "sdtContent"))
    paragraph = ET.Element(qn(W, "p"))
    paragraph_properties = ET.SubElement(paragraph, qn(W, "pPr"))
    ET.SubElement(
        paragraph_properties,
        qn(W, "pStyle"),
        {qn(W, "val"): "TOCHeading"},
    )
    run = ET.SubElement(paragraph, qn(W, "r"))
    ET.SubElement(run, qn(W, "t")).text = "ЗМІСТ"
    content.append(paragraph)
    return toc


def _section_xml() -> ET.Element:
    section = ET.Element(qn(W, "sectPr"))
    ET.SubElement(
        section,
        qn(W, "pgMar"),
        {
            qn(W, "left"): "1417",
            qn(W, "right"): "567",
        },
    )
    return section


def _relationships_xml() -> bytes:
    return ET.tostring(
        ET.Element(qn(PR, "Relationships")),
        encoding="utf-8",
        xml_declaration=True,
    )


def _content_types_xml() -> bytes:
    return ET.tostring(
        ET.Element(qn(CT, "Types")),
        encoding="utf-8",
        xml_declaration=True,
    )


class AppendDocxBodyTests(unittest.TestCase):
    def test_preserves_blank_template_page_without_adding_page_break(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "source.docx"
            with zipfile.ZipFile(source_path, "w") as archive:
                archive.writestr(
                    "word/document.xml",
                    _document_xml(_paragraph("Markdown"), _section_xml()),
                )
                archive.writestr("word/_rels/document.xml.rels", _relationships_xml())
                archive.writestr("[Content_Types].xml", _content_types_xml())

            destination_parts = {
                "word/document.xml": _document_xml(
                    _paragraph("Template"),
                    _paragraph(),
                    _section_xml(),
                ),
                "word/_rels/document.xml.rels": _relationships_xml(),
                "[Content_Types].xml": _content_types_xml(),
            }

            _append_docx_body(destination_parts, source_path)

            document = ET.fromstring(destination_parts["word/document.xml"])
            body = document.find("w:body", {"w": W})
            self.assertIsNotNone(body)
            assert body is not None
            elements = list(body)
            page_breaks = [
                node
                for element in elements
                for node in element.findall(".//w:br", {"w": W})
                if node.get(qn(W, "type")) == "page"
            ]
            texts = [
                "".join(node.itertext())
                for node in elements
                if node.tag == qn(W, "p")
            ]
            final_section = elements[-1]
            self.assertEqual(final_section.tag, qn(W, "sectPr"))
            page_margins = final_section.find("w:pgMar", {"w": W})

            self.assertEqual(page_breaks, [])
            self.assertEqual(texts, ["Template", "", "Markdown"])
            self.assertIsNotNone(page_margins)
            assert page_margins is not None
            self.assertEqual(page_margins.get(qn(W, "left")), "1417")
            self.assertEqual(page_margins.get(qn(W, "right")), "567")


class TableOfContentsTests(unittest.TestCase):
    def test_toc_styles_have_distinct_indents_for_three_levels(self) -> None:
        styles = ET.Element(qn(W, "styles"))
        for level in range(1, 4):
            style = ET.SubElement(
                styles,
                qn(W, "style"),
                {qn(W, "type"): "paragraph", qn(W, "styleId"): f"TOC{level}"},
            )
            properties = ET.SubElement(style, qn(W, "pPr"))
            ET.SubElement(
                properties,
                qn(W, "ind"),
                {qn(W, "firstLine"): "0", qn(W, "hanging"): "0"},
            )
            if level == 1:
                ET.SubElement(properties, qn(W, "ind"), {qn(W, "left"): "720"})

        _set_toc_style_indents(styles)

        for level in range(1, 4):
            indentation = styles.find(
                f"./w:style[@w:styleId='TOC{level}']/w:pPr/w:ind", {"w": W}
            )
            self.assertIsNotNone(indentation)
            assert indentation is not None
            self.assertEqual(indentation.get(qn(W, "left")), str((level - 1) * 360))
            self.assertIsNone(indentation.get(qn(W, "firstLine")))
            self.assertIsNone(indentation.get(qn(W, "hanging")))
            self.assertEqual(
                len(
                    styles.findall(
                        f"./w:style[@w:styleId='TOC{level}']/w:pPr/w:ind",
                        {"w": W},
                    )
                ),
                1,
            )

    def test_abstract_front_matter_is_excluded_from_outline(self) -> None:
        parts = {
            "word/document.xml": _document_xml(
                _heading("ДЕКЛАРАЦІЯ ПРО ДОТРИМАННЯ АКАДЕМІЧНОЇ ДОБРОЧЕСНОСТІ"),
                _heading("РЕФЕРАТ"),
                _heading("Анотація", "Heading2"),
                _heading("Abstract", "Heading2"),
            )
        }

        _exclude_front_matter_from_toc(parts)

        document = ET.fromstring(parts["word/document.xml"])
        paragraphs = document.findall("./w:body/w:p", {"w": W})
        self.assertEqual(len(paragraphs), 4)
        for paragraph, expected_style in zip(
            paragraphs, ["Heading1", "Heading1", "Heading2", "Heading2"]
        ):
            style = paragraph.find("w:pPr/w:pStyle", {"w": W})
            outline_level = paragraph.find("w:pPr/w:outlineLvl", {"w": W})
            self.assertIsNotNone(style)
            self.assertIsNotNone(outline_level)
            assert style is not None and outline_level is not None
            self.assertEqual(style.get(qn(W, "val")), expected_style)
            self.assertEqual(outline_level.get(qn(W, "val")), "9")

    def test_toc_is_placed_before_abbreviations_heading(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "body.docx"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "word/document.xml",
                    _document_xml(
                        _heading("РЕФЕРАТ"),
                        _heading("ПЕРЕЛІК УМОВНИХ СКОРОЧЕНЬ"),
                        _heading("ВСТУП"),
                        _toc(),
                        _section_xml(),
                    ),
                )

            _move_toc_before_abbreviations(path)

            with zipfile.ZipFile(path) as archive:
                document = ET.fromstring(archive.read("word/document.xml"))
            body = document.find("w:body", {"w": W})
            self.assertIsNotNone(body)
            assert body is not None
            children = list(body)
            toc_index = next(
                i for i, child in enumerate(children) if child.tag == qn(W, "sdt")
            )
            abbreviations_index = next(
                i
                for i, child in enumerate(children)
                if child.find("w:pPr/w:pStyle", {"w": W}) is not None
                and "".join(node.text or "" for node in child.findall(".//w:t", {"w": W}))
                == "ПЕРЕЛІК УМОВНИХ СКОРОЧЕНЬ"
            )
            self.assertEqual(toc_index + 1, abbreviations_index)


if __name__ == "__main__":
    unittest.main()
