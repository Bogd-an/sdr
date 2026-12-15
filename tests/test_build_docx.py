from __future__ import annotations

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "maga" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from build_docx import _append_docx_body, qn  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
