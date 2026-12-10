"""Normalize tables and figures in generated DOCX files."""

from __future__ import annotations

import io
import math
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
XML = "http://www.w3.org/XML/1998/namespace"
NS = {"w": W, "wp": WP, "a": A, "m": M}
EMU_PER_TWIP = 635
DEFAULT_PAGE_WIDTH = 11906
DEFAULT_PAGE_HEIGHT = 16838
DEFAULT_CONTENT_WIDTH = 9922
DEFAULT_CONTENT_HEIGHT = 14570
PPR_ORDER = (
    "pStyle",
    "keepNext",
    "keepLines",
    "pageBreakBefore",
    "framePr",
    "widowControl",
    "numPr",
    "suppressLineNumbers",
    "pBdr",
    "shd",
    "tabs",
    "suppressAutoHyphens",
    "kinsoku",
    "wordWrap",
    "overflowPunct",
    "topLinePunct",
    "autoSpaceDE",
    "autoSpaceDN",
    "bidi",
    "adjustRightInd",
    "snapToGrid",
    "spacing",
    "ind",
    "contextualSpacing",
    "mirrorIndents",
    "suppressOverlap",
    "jc",
    "textDirection",
    "textAlignment",
    "textboxTightWrap",
    "outlineLvl",
    "divId",
    "cnfStyle",
    "rPr",
    "sectPr",
    "pPrChange",
)
RPR_ORDER = (
    "rStyle",
    "rFonts",
    "b",
    "bCs",
    "i",
    "iCs",
    "caps",
    "smallCaps",
    "strike",
    "dstrike",
    "outline",
    "shadow",
    "emboss",
    "imprint",
    "noProof",
    "snapToGrid",
    "vanish",
    "webHidden",
    "color",
    "spacing",
    "w",
    "kern",
    "position",
    "sz",
    "szCs",
    "highlight",
    "u",
    "effect",
    "bdr",
    "shd",
    "fitText",
    "vertAlign",
    "rtl",
    "cs",
    "em",
    "lang",
    "eastAsianLayout",
    "specVanish",
    "oMath",
    "rPrChange",
)
TBLPR_ORDER = (
    "tblStyle",
    "tblpPr",
    "tblOverlap",
    "bidiVisual",
    "tblStyleRowBandSize",
    "tblStyleColBandSize",
    "tblW",
    "jc",
    "tblCellSpacing",
    "tblInd",
    "tblBorders",
    "shd",
    "tblLayout",
    "tblCellMar",
    "tblLook",
    "tblCaption",
    "tblDescription",
    "tblPrChange",
)
TCPR_ORDER = (
    "tcW",
    "gridSpan",
    "hMerge",
    "vMerge",
    "tcBorders",
    "shd",
    "noWrap",
    "tcMar",
    "textDirection",
    "tcFitText",
    "vAlign",
    "hideMark",
    "headers",
    "cellIns",
    "cellDel",
    "cellMerge",
    "tcPrChange",
)
TRPR_ORDER = (
    "cnfStyle",
    "divId",
    "gridBefore",
    "gridAfter",
    "wBefore",
    "wAfter",
    "cantSplit",
    "trHeight",
    "tblHeader",
    "tblCellSpacing",
    "jc",
    "hidden",
    "ins",
    "del",
    "trPrChange",
)
ET.register_namespace("w", W)
ET.register_namespace("wp", WP)
ET.register_namespace("a", A)
ET.register_namespace("m", M)
ET.register_namespace("xml", XML)


def _register_namespaces(content: bytes) -> None:
    for _, (prefix, uri) in ET.iterparse(
        io.BytesIO(content), events=("start-ns",)
    ):
        if prefix not in {"xml", "xmlns"} and not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)


def _element(parent: ET.Element, tag: str, index: int = -1) -> ET.Element:
    child = parent.find(tag, NS)
    if child is None:
        child = ET.Element(f"{{{W}}}{tag.split(':')[-1]}")
        if index < 0:
            parent.append(child)
        else:
            parent.insert(index, child)
    return child


def _ordered_element(
    parent: ET.Element, tag: str, order: tuple[str, ...]
) -> ET.Element:
    child = parent.find(tag, NS)
    if child is not None:
        return child
    local_name = tag.split(":")[-1]
    target_order = order.index(local_name)
    index = next(
        (
            index
            for index, existing in enumerate(parent)
            if existing.tag.startswith(f"{{{W}}}")
            and existing.tag.split("}")[-1] in order
            and order.index(existing.tag.split("}")[-1]) > target_order
        ),
        len(parent),
    )
    child = ET.Element(f"{{{W}}}{local_name}")
    parent.insert(index, child)
    return child


def _set_attr(element: ET.Element, name: str, value: str) -> None:
    element.set(f"{{{W}}}{name}", value)


def _page_content_area(document: ET.Element) -> tuple[int, int]:
    sections = document.findall(".//w:sectPr", NS)
    widths: list[int] = []
    heights: list[int] = []
    for section in sections:
        page = section.find("w:pgSz", NS)
        margins = section.find("w:pgMar", NS)
        width = (
            int(page.get(f"{{{W}}}w", DEFAULT_PAGE_WIDTH))
            if page is not None
            else DEFAULT_PAGE_WIDTH
        )
        height = (
            int(page.get(f"{{{W}}}h", DEFAULT_PAGE_HEIGHT))
            if page is not None
            else DEFAULT_PAGE_HEIGHT
        )
        left = 1417 if margins is None else int(margins.get(f"{{{W}}}left", "1417"))
        right = 567 if margins is None else int(margins.get(f"{{{W}}}right", "567"))
        top = 1134 if margins is None else int(margins.get(f"{{{W}}}top", "1134"))
        bottom = 1134 if margins is None else int(margins.get(f"{{{W}}}bottom", "1134"))
        gutter = int(margins.get(f"{{{W}}}gutter", "0")) if margins is not None else 0
        width -= left + right + gutter
        height -= top + bottom
        widths.append(width)
        heights.append(height)
    if not widths:
        return DEFAULT_CONTENT_WIDTH, DEFAULT_CONTENT_HEIGHT
    return min(widths), min(heights)


def _column_widths(table: ET.Element, table_width: int) -> list[int]:
    grid = table.find("w:tblGrid", NS)
    rows = table.findall("w:tr", NS)
    column_count = len(grid.findall("w:gridCol", NS)) if grid is not None else 0
    for row in rows:
        cursor = 0
        for cell in row.findall("w:tc", NS):
            span = cell.find("w:tcPr/w:gridSpan", NS)
            cursor += int(span.get(f"{{{W}}}val", "1")) if span is not None else 1
        column_count = max(column_count, cursor)
    if column_count == 0:
        return []

    first_row_text = " ".join(
        " ".join(node.text or "" for node in cell.findall(".//w:t", NS)).strip()
        for cell in rows[0].findall("w:tc", NS)
    )
    if (
        column_count == 16
        and "Січ" in first_row_text
        and "Лют" in first_row_text
        and "Етап" in first_row_text
    ):
        fixed_widths = [260, 1250, 1450, 1500]
        month_width = (table_width - sum(fixed_widths)) // 12
        widths = fixed_widths + [month_width] * 12
        widths[-1] += table_width - sum(widths)
        return widths

    lengths: list[list[int]] = [[] for _ in range(column_count)]
    for row in rows:
        cursor = 0
        for cell in row.findall("w:tc", NS):
            span = cell.find("w:tcPr/w:gridSpan", NS)
            span_count = int(span.get(f"{{{W}}}val", "1")) if span is not None else 1
            text = " ".join(
                node.text or "" for node in cell.findall(".//w:t", NS)
            ).strip()
            if text:
                share = min(len(text), 300) / span_count
                for index in range(cursor, min(cursor + span_count, column_count)):
                    lengths[index].append(share)
            cursor += span_count

    weights = [
        min(8.5, max(2.5, math.sqrt(sum(values) / len(values))))
        if values
        else 2.5
        for values in lengths
    ]
    minimum = min(700, table_width // column_count)
    distributable = table_width - minimum * column_count
    total_weight = sum(weights)
    widths = [
        minimum + int(distributable * weight / total_weight)
        for weight in weights
    ]
    widths[-1] += table_width - sum(widths)
    if column_count >= 4:
        first_column_minimum = int(
            table_width * min(0.22, 0.18 + 0.01 * max(0, 8 - column_count))
        )
        if widths[0] < first_column_minimum:
            remaining_width = table_width - first_column_minimum
            other_widths = widths[1:]
            other_total = sum(other_widths)
            widths = [first_column_minimum] + [
                int(remaining_width * width / other_total)
                for width in other_widths
            ]
            widths[-1] += table_width - sum(widths)
    return widths


def _is_numeric_value(text: str) -> bool:
    value = " ".join(text.split())
    return bool(
        re.fullmatch(
            r"[+\-−]?(?:\d[\d\s.,–−-]*|[—–])"
            r"(?:\s*(?:%|грн|шт\.?|комплектів|років|дБ|МГц|кГц|ГГц|мм|см|Вт|мВт|год|міс\.?))?",
            value,
            flags=re.IGNORECASE,
        )
    )


def _set_table_borders(properties: ET.Element) -> None:
    borders = _ordered_element(properties, "w:tblBorders", TBLPR_ORDER)
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        border = _element(borders, f"w:{side}")
        border.attrib.update(
            {
                f"{{{W}}}val": "single",
                f"{{{W}}}sz": "4",
                f"{{{W}}}space": "0",
                f"{{{W}}}color": "A6A6A6",
            }
        )


def _format_paragraph(
    paragraph: ET.Element,
    alignment: str,
    keep_next: bool = False,
    suppress_hyphenation: bool = False,
) -> None:
    properties = _element(paragraph, "w:pPr", 0)
    spacing = _ordered_element(properties, "w:spacing", PPR_ORDER)
    for name, value in (
        ("before", "0"),
        ("after", "0"),
        ("line", "240"),
        ("lineRule", "auto"),
    ):
        _set_attr(spacing, name, value)
    indent = _ordered_element(properties, "w:ind", PPR_ORDER)
    for name in ("left", "right", "firstLine", "hanging"):
        _set_attr(indent, name, "0")
    justification = _ordered_element(properties, "w:jc", PPR_ORDER)
    _set_attr(justification, "val", alignment)
    if keep_next and properties.find("w:keepNext", NS) is None:
        _ordered_element(properties, "w:keepNext", PPR_ORDER)
    if suppress_hyphenation:
        _ordered_element(properties, "w:suppressAutoHyphens", PPR_ORDER)
        word_wrap = _ordered_element(properties, "w:wordWrap", PPR_ORDER)
        _set_attr(word_wrap, "val", "1")


def _format_run(run: ET.Element, font_size: int, bold: bool = False) -> None:
    properties = _element(run, "w:rPr", 0)
    fonts = _ordered_element(properties, "w:rFonts", RPR_ORDER)
    fonts.attrib.update(
        {
            f"{{{W}}}ascii": "Times New Roman",
            f"{{{W}}}hAnsi": "Times New Roman",
            f"{{{W}}}eastAsia": "Times New Roman",
            f"{{{W}}}cs": "Times New Roman",
        }
    )
    for tag in ("sz", "szCs"):
        size = _ordered_element(properties, f"w:{tag}", RPR_ORDER)
        _set_attr(size, "val", str(font_size))
    if bold:
        for tag in ("b", "bCs"):
            _ordered_element(properties, f"w:{tag}", RPR_ORDER)


def _format_table(table: ET.Element, available_width: int) -> None:
    column_widths = _column_widths(table, available_width)
    if not column_widths:
        return
    rows = table.findall("w:tr", NS)
    column_count = len(column_widths)
    font_size = 18 if column_count >= 7 else 20 if column_count >= 5 else 22
    first_row_text = " ".join(
        " ".join(node.text or "" for node in cell.findall(".//w:t", NS)).strip()
        for cell in rows[0].findall("w:tc", NS)
    )
    is_gantt = (
        "Січ" in first_row_text
        and "Лют" in first_row_text
        and "Етап" in first_row_text
    )
    is_matrix = column_count == 5 and (
        "Фактори" in first_row_text
        or "Профіль" in first_row_text
        or "Сильні" in first_row_text
        or "Ціннісна" in first_row_text
    )

    if is_gantt:
        for row in rows[1:]:
            cells = row.findall("w:tc", NS)
            for cell in cells:
                cell_text_nodes = cell.findall(".//w:t", NS)
                cell_text = " ".join(node.text or "" for node in cell_text_nodes).strip()
                if cell_text == "—":
                    for node in cell_text_nodes:
                        node.text = ""
            index = 4
            while index < len(cells):
                cell_text = " ".join(
                    node.text or "" for node in cells[index].findall(".//w:t", NS)
                ).strip()
                if not cell_text:
                    index += 1
                    continue
                if "◆" in cell_text:
                    index += 1
                    continue
                end = index + 1
                while end < len(cells):
                    next_text = " ".join(
                        node.text or ""
                        for node in cells[end].findall(".//w:t", NS)
                    ).strip()
                    if not next_text or "◆" in next_text:
                        break
                    end += 1
                if end - index > 1:
                    cell_properties = _element(cells[index], "w:tcPr", 0)
                    span = _element(cell_properties, "w:gridSpan", 0)
                    span.set(f"{{{W}}}val", str(end - index))
                    for extra in cells[index + 1 : end]:
                        row.remove(extra)
                    cells = row.findall("w:tc", NS)
                index += 1

    properties = _element(table, "w:tblPr", 0)
    width = _ordered_element(properties, "w:tblW", TBLPR_ORDER)
    width.attrib.update(
        {f"{{{W}}}w": str(available_width), f"{{{W}}}type": "dxa"}
    )
    indent = _ordered_element(properties, "w:tblInd", TBLPR_ORDER)
    indent.attrib.update({f"{{{W}}}w": "0", f"{{{W}}}type": "dxa"})
    layout = _ordered_element(properties, "w:tblLayout", TBLPR_ORDER)
    _set_attr(layout, "type", "fixed")
    alignment = _ordered_element(properties, "w:jc", TBLPR_ORDER)
    _set_attr(alignment, "val", "center")
    margins = _ordered_element(properties, "w:tblCellMar", TBLPR_ORDER)
    for side, value in (("top", 50), ("left", 90), ("bottom", 50), ("right", 90)):
        margin = _element(margins, f"w:{side}")
        margin.attrib.update(
            {f"{{{W}}}w": str(value), f"{{{W}}}type": "dxa"}
        )
    _set_table_borders(properties)

    grid = table.find("w:tblGrid", NS)
    if grid is None:
        grid = ET.Element(f"{{{W}}}tblGrid")
        table.insert(list(table).index(properties) + 1, grid)
    grid_columns = grid.findall("w:gridCol", NS)
    while len(grid_columns) < column_count:
        grid_column = ET.SubElement(grid, f"{{{W}}}gridCol")
        grid_columns.append(grid_column)
    for grid_column, column_width in zip(grid_columns, column_widths):
        _set_attr(grid_column, "w", str(column_width))
    for extra in grid_columns[column_count:]:
        grid.remove(extra)

    numeric_columns: set[int] = set()
    body_rows = rows[1:]
    for column_index in range(column_count):
        values: list[str] = []
        for row in body_rows:
            cursor = 0
            for cell in row.findall("w:tc", NS):
                span = cell.find("w:tcPr/w:gridSpan", NS)
                span_count = int(span.get(f"{{{W}}}val", "1")) if span is not None else 1
                text = " ".join(
                    node.text or "" for node in cell.findall(".//w:t", NS)
                ).strip()
                if cursor == column_index and span_count == 1 and text:
                    values.append(text)
                cursor += span_count
        if values and sum(_is_numeric_value(value) for value in values) / len(values) >= 0.75:
            numeric_columns.add(column_index)

    for row_index, row in enumerate(rows):
        row_properties = row.find("w:trPr", NS)
        if row_properties is None:
            row_properties = ET.Element(f"{{{W}}}trPr")
            row.insert(0, row_properties)
        if row_index == 0:
            repeat = _ordered_element(row_properties, "w:tblHeader", TRPR_ORDER)
            _set_attr(repeat, "val", "true")
        if row_properties.find("w:cantSplit", NS) is None:
            _ordered_element(row_properties, "w:cantSplit", TRPR_ORDER)

        cursor = 0
        for cell in row.findall("w:tc", NS):
            cell_properties = _element(cell, "w:tcPr", 0)
            column_index = cursor
            shading = _ordered_element(cell_properties, "w:shd", TCPR_ORDER)
            cell_text = " ".join(
                node.text or "" for node in cell.findall(".//w:t", NS)
            ).strip()
            gantt_palette = (
                "73BFD9",
                "76C7A0",
                "F4C95D",
                "A992C7",
                "5F96D0",
                "E39A62",
            )
            if row_index == 0:
                fill = "FFFFFF"
            elif is_gantt:
                if column_index < 4:
                    fill = "FFFFFF"
                elif cell_text:
                    fill = gantt_palette[(row_index - 1) % len(gantt_palette)]
                else:
                    fill = "FFFFFF"
            elif is_matrix:
                if column_index == 0:
                    fill = "F2F2F2"
                elif column_index in (1, 2):
                    fill = "E2F0D9" if row_index % 2 == 1 else "F4F8F1"
                elif column_index in (3, 4):
                    fill = "F4CCCC" if "Фактори" in first_row_text else "F2F2F2"
                else:
                    fill = "FFFFFF"
            else:
                if column_index == 0 and row_index > 0:
                    fill = "FFFFFF"
                else:
                    fill = "FFFFFF"
            shading.attrib.update(
                {
                    f"{{{W}}}val": "clear",
                    f"{{{W}}}fill": fill,
                }
            )
            span = cell_properties.find("w:gridSpan", NS)
            span_count = int(span.get(f"{{{W}}}val", "1")) if span is not None else 1
            cell_width = sum(column_widths[cursor : cursor + span_count])
            cursor += span_count
            cell_width_node = _element(cell_properties, "w:tcW", 0)
            cell_width_node.attrib.update(
                {f"{{{W}}}w": str(cell_width), f"{{{W}}}type": "dxa"}
            )
            vertical = _ordered_element(cell_properties, "w:vAlign", TCPR_ORDER)
            _set_attr(vertical, "val", "center" if row_index == 0 else "top")
            for paragraph in cell.findall("w:p", NS):
                paragraph_alignment = (
                    "center"
                    if row_index == 0
                    else "center"
                    if is_gantt and column_index >= 4
                    else "right"
                    if span_count == 1 and cursor - span_count in numeric_columns
                    else "left"
                )
                _format_paragraph(
                    paragraph,
                    paragraph_alignment,
                    suppress_hyphenation=row_index > 0,
                )
                for run in paragraph.findall(".//w:r", NS):
                    make_bold = (
                        row_index == 0
                        or (row_index > 0 and column_index == 0)
                        or (is_gantt and column_index >= 4 and bool(cell_text))
                    )
                    if is_gantt:
                        if row_index == 0:
                            run_font_size = 10 if column_index >= 4 else 12
                        elif column_index >= 4:
                            run_font_size = 11
                        elif column_index == 0:
                            run_font_size = 12
                        elif column_index == 3:
                            run_font_size = 11
                        else:
                            run_font_size = 12
                    else:
                        run_font_size = font_size
                    _format_run(run, run_font_size, bold=make_bold)
                    if row_index == 0:
                        run_properties = run.find("w:rPr", NS)
                        if run_properties is not None:
                            color = _ordered_element(run_properties, "w:color", RPR_ORDER)
                            _set_attr(color, "val", "000000")


def _format_code_and_lists(document: ET.Element) -> None:
    numbered_counters: dict[tuple[str, int], int] = {}
    previous_was_list = False
    previous_num_id = ""
    for paragraph in document.findall(".//w:p", NS):
        style = paragraph.find("w:pPr/w:pStyle", NS)
        style_name = style.get(f"{{{W}}}val", "") if style is not None else ""
        properties = paragraph.find("w:pPr", NS)
        if properties is None:
            properties = ET.Element(f"{{{W}}}pPr")
            paragraph.insert(0, properties)

        if style_name == "SourceCode":
            _format_paragraph(paragraph, "left", suppress_hyphenation=True)
            spacing = properties.find("w:spacing", NS)
            if spacing is not None:
                spacing.attrib.update(
                    {
                        f"{{{W}}}line": "260",
                        f"{{{W}}}lineRule": "auto",
                        f"{{{W}}}before": "0",
                        f"{{{W}}}after": "0",
                    }
                )
            for run in paragraph.findall(".//w:r", NS):
                _format_run(run, 18)
            continue

        num_pr = properties.find("w:numPr", NS)
        if num_pr is None:
            previous_was_list = False
            previous_num_id = ""
            continue
        ilvl = int(num_pr.find("w:ilvl", NS).get(f"{{{W}}}val", "0")) if num_pr.find("w:ilvl", NS) is not None else 0
        num_id_node = num_pr.find("w:numId", NS)
        num_id = num_id_node.get(f"{{{W}}}val", "0") if num_id_node is not None else "0"
        properties.remove(num_pr)
        if num_id == "1000":
            marker = "•"
        else:
            key = (num_id, ilvl)
            if not previous_was_list or previous_num_id != num_id:
                numbered_counters[key] = 0
            numbered_counters[key] = numbered_counters.get(key, 0) + 1
            marker = f"{numbered_counters[key]}."
        indent = _ordered_element(properties, "w:ind", PPR_ORDER)
        left = 709 + 709 * ilvl
        indent.attrib.update(
            {
                f"{{{W}}}left": str(left),
                f"{{{W}}}hanging": "709",
                f"{{{W}}}firstLine": "-709",
                f"{{{W}}}right": "0",
            }
        )
        _format_paragraph(paragraph, "left")
        spacing = properties.find("w:spacing", NS)
        if spacing is None:
            spacing = _ordered_element(properties, "w:spacing", PPR_ORDER)
        spacing.attrib.update(
            {
                f"{{{W}}}before": "0",
                f"{{{W}}}after": "0",
                f"{{{W}}}line": "360",
                f"{{{W}}}lineRule": "auto",
            }
        )
        indent = _ordered_element(properties, "w:ind", PPR_ORDER)
        indent.attrib.update(
            {
                f"{{{W}}}left": str(left),
                f"{{{W}}}hanging": "709",
                f"{{{W}}}firstLine": "-709",
                f"{{{W}}}right": "0",
            }
        )
        marker_run = ET.Element(f"{{{W}}}r")
        _format_run(marker_run, 24)
        marker_text = ET.SubElement(marker_run, f"{{{W}}}t")
        marker_text.set(f"{{{XML}}}space", "preserve")
        marker_text.text = f"{marker}\u00a0"
        paragraph.insert(1, marker_run)
        previous_was_list = True
        previous_num_id = num_id


def _format_math_runs(document: ET.Element) -> None:
    for math_run in document.findall(".//m:r", {"m": M}):
        math_properties = math_run.find("m:rPr", {"m": M})
        if math_properties is None:
            math_properties = ET.Element(f"{{{M}}}rPr")
            math_run.insert(0, math_properties)
        word_properties = math_properties.find("w:rPr", NS)
        if word_properties is None:
            word_properties = ET.Element(f"{{{W}}}rPr")
            math_properties.append(word_properties)
        fonts = word_properties.find("w:rFonts", NS)
        if fonts is None:
            fonts = ET.Element(f"{{{W}}}rFonts")
            word_properties.append(fonts)
        fonts.attrib.update({
            f"{{{W}}}ascii": "Times New Roman",
            f"{{{W}}}hAnsi": "Times New Roman",
            f"{{{W}}}eastAsia": "Times New Roman",
            f"{{{W}}}cs": "Times New Roman",
        })
        for tag in ("sz", "szCs"):
            size = word_properties.find(f"w:{tag}", NS)
            if size is None:
                size = ET.Element(f"{{{W}}}{tag}")
                word_properties.append(size)
            size.set(f"{{{W}}}val", "36")


def _format_formulas(document: ET.Element, available_width: int) -> None:
    counters: dict[str, int] = {}
    chapter = ""
    for paragraph in document.findall(".//w:p", NS):
        style = paragraph.find("w:pPr/w:pStyle", NS)
        style_name = style.get(f"{{{W}}}val", "") if style is not None else ""
        text = "".join(node.text or "" for node in paragraph.findall(".//w:t", NS)).strip()
        if style_name in {"Heading1", "Heading2", "Heading3"}:
            chapter_match = re.search(
                r"(?i)^(?:РОЗДІЛ\s+)?([0-9]+)\.|^ДОДАТОК\s+([А-ЯІЇЄҐ])",
                text,
            )
            if chapter_match:
                chapter = chapter_match.group(1) or chapter_match.group(2)
        if paragraph.find(".//m:oMathPara", {"m": M}) is None:
            continue
        counters[chapter] = counters.get(chapter, 0) + 1
        formula_number = f"{chapter}.{counters[chapter]}" if chapter else str(counters[chapter])

        parent = next(
            (candidate for candidate in document.findall(".//w:body/w:p", NS) if candidate is paragraph),
            None,
        )
        if parent is None:
            body = document.find("w:body", NS)
            parent = body
            index = list(body).index(paragraph)
        else:
            body = document.find("w:body", NS)
            index = list(body).index(paragraph)

        formula_paragraph = ET.Element(f"{{{W}}}p")
        formula_properties = ET.SubElement(formula_paragraph, f"{{{W}}}pPr")
        ET.SubElement(formula_properties, f"{{{W}}}jc", {f"{{{W}}}val": "center"})
        for child in list(paragraph):
            if child.tag != f"{{{W}}}pPr":
                formula_paragraph.append(child)
        for run in formula_paragraph.findall(".//w:r", NS):
            _format_run(run, 36)
        for math_run in formula_paragraph.findall(".//m:r", {"m": M}):
            math_properties = math_run.find("m:rPr", {"m": M})
            if math_properties is None:
                math_properties = ET.Element(f"{{{M}}}rPr")
                math_run.insert(0, math_properties)
            for tag in ("sz", "szCs"):
                size = math_properties.find(f"w:{tag}", NS)
                if size is None:
                    size = ET.Element(f"{{{W}}}{tag}")
                    math_properties.append(size)
                size.set(f"{{{W}}}val", "36")
        spacing = _ordered_element(formula_properties, "w:spacing", PPR_ORDER)
        spacing.attrib.update({
            f"{{{W}}}before": "120",
            f"{{{W}}}after": "120",
            f"{{{W}}}line": "360",
            f"{{{W}}}lineRule": "auto",
        })

        table = ET.Element(f"{{{W}}}tbl")
        properties = ET.SubElement(table, f"{{{W}}}tblPr")
        width = ET.SubElement(properties, f"{{{W}}}tblW", {f"{{{W}}}w": str(available_width), f"{{{W}}}type": "dxa"})
        layout = ET.SubElement(properties, f"{{{W}}}tblLayout", {f"{{{W}}}type": "fixed"})
        alignment = ET.SubElement(properties, f"{{{W}}}jc", {f"{{{W}}}val": "center"})
        borders = ET.SubElement(properties, f"{{{W}}}tblBorders")
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
            ET.SubElement(borders, f"{{{W}}}{side}", {f"{{{W}}}val": "nil"})
        grid = ET.SubElement(table, f"{{{W}}}tblGrid")
        left_width = 1800
        right_width = 2200
        center_width = available_width - left_width - right_width
        for value in (left_width, center_width, right_width):
            ET.SubElement(grid, f"{{{W}}}gridCol", {f"{{{W}}}w": str(value)})
        row = ET.SubElement(table, f"{{{W}}}tr")
        row_properties = ET.SubElement(row, f"{{{W}}}trPr")
        ET.SubElement(row_properties, f"{{{W}}}cantSplit")
        for value in (left_width, center_width, right_width):
            cell = ET.SubElement(row, f"{{{W}}}tc")
            tcpr = ET.SubElement(cell, f"{{{W}}}tcPr")
            ET.SubElement(tcpr, f"{{{W}}}tcW", {f"{{{W}}}w": str(value), f"{{{W}}}type": "dxa"})
            ET.SubElement(cell, f"{{{W}}}p")
        cells = row.findall("w:tc", NS)
        for child in list(formula_paragraph):
            cells[1].find("w:p", NS).append(child)
        number_p = cells[2].find("w:p", NS)
        number_p_pr = ET.SubElement(number_p, f"{{{W}}}pPr")
        ET.SubElement(number_p_pr, f"{{{W}}}jc", {f"{{{W}}}val": "right"})
        ET.SubElement(number_p_pr, f"{{{W}}}keepLines")
        ET.SubElement(number_p_pr, f"{{{W}}}ind", {
            f"{{{W}}}left": "0",
            f"{{{W}}}right": "0",
            f"{{{W}}}firstLine": "0",
            f"{{{W}}}hanging": "0",
        })
        number_run = ET.SubElement(number_p, f"{{{W}}}r")
        number_run_pr = ET.SubElement(number_run, f"{{{W}}}rPr")
        _format_run(number_run, 28)
        number_text = ET.SubElement(number_run, f"{{{W}}}t")
        number_text.text = f"({formula_number})"

        body.remove(paragraph)
        body.insert(index, table)


def _format_figures(
    document: ET.Element, available_width: int, available_height: int
) -> None:
    max_width = available_width * EMU_PER_TWIP
    max_height = int(available_height * EMU_PER_TWIP * 0.85)
    for paragraph in list(document.findall(".//w:p", NS)):
        style = paragraph.find("w:pPr/w:pStyle", NS)
        style_name = style.get(f"{{{W}}}val", "") if style is not None else ""
        drawings = paragraph.findall(".//w:drawing", NS)
        if not drawings and style_name not in {"CaptionedFigure", "ImageCaption"}:
            continue
        is_figure = bool(drawings)
        _format_paragraph(
            paragraph,
            "center",
            keep_next=is_figure,
        )
        if style_name == "ImageCaption":
            for run in paragraph.findall(".//w:r", NS):
                _format_run(run, 24)
            properties = paragraph.find("w:pPr", NS)
            if properties is not None:
                spacing = properties.find("w:spacing", NS)
                if spacing is not None:
                    spacing.attrib.update({
                        f"{{{W}}}before": "60",
                        f"{{{W}}}after": "180",
                        f"{{{W}}}line": "240",
                        f"{{{W}}}lineRule": "auto",
                    })
        for drawing in drawings:
            frame = drawing.find(".//wp:inline", NS)
            if frame is None:
                frame = drawing.find(".//wp:anchor", NS)
            extent = frame.find("wp:extent", NS) if frame is not None else None
            if extent is None:
                continue
            current_width = int(extent.get("cx", "0"))
            current_height = int(extent.get("cy", "0"))
            if current_width <= 0 or current_height <= 0:
                continue
            scale = min(1.0, max_width / current_width, max_height / current_height)
            if scale >= 1:
                continue
            new_width = int(current_width * scale)
            new_height = int(current_height * scale)
            extent.set("cx", str(new_width))
            extent.set("cy", str(new_height))
            for transform in frame.findall(".//a:xfrm/a:ext", NS):
                transform.set("cx", str(new_width))
                transform.set("cy", str(new_height))


def _format_table_captions(document: ET.Element) -> None:
    caption_pattern = re.compile(
        r"^Таблиця\s+(?:\d+(?:\.\d+)?|[А-ЯІЇЄҐ]\.\d+)\s+[–—-]\s*\S"
    )
    continuation_pattern = re.compile(
        r"^Продовження\s+таблиці\s+(?:\d+(?:\.\d+)?|[А-ЯІЇЄҐ]\.\d+)$"
    )
    body = document.find("w:body", NS)
    if body is None:
        return
    for paragraph in body.findall("w:p", NS):
        text = "".join(
            node.text or "" for node in paragraph.findall(".//w:t", NS)
        ).strip()
        if not (caption_pattern.match(text) or continuation_pattern.match(text)):
            continue
        _format_paragraph(paragraph, "right", keep_next=True)
        properties = paragraph.find("w:pPr", NS)
        if properties is not None:
            _ordered_element(properties, "w:keepLines", PPR_ORDER)
            spacing = properties.find("w:spacing", NS)
            if spacing is not None:
                _set_attr(spacing, "before", "120")
                _set_attr(spacing, "after", "60")
        for run in paragraph.findall(".//w:r", NS):
            _format_run(run, 24, bold=True)




def format_docx_layout(path: Path) -> None:
    document_part = "word/document.xml"
    with zipfile.ZipFile(path, "r") as source:
        content = source.read(document_part)
        _register_namespaces(content)
        document = ET.fromstring(content)
        available_width, available_height = _page_content_area(document)
        for table in document.findall(".//w:tbl", NS):
            first_row_text = " ".join(
                " ".join(
                    node.text or ""
                    for node in cell.findall(".//w:t", NS)
                ).strip()
                for cell in table.findall("w:tr", NS)[0].findall("w:tc", NS)
            )
            is_gantt_table = (
                "Січ" in first_row_text
                and "Лют" in first_row_text
                and "Етап" in first_row_text
            )
            _format_table(table, available_width)
        body = document.find("w:body", NS)
        if body is not None:
            children = list(body)
            for index, element in enumerate(children):
                if element.tag != f"{{{W}}}tbl":
                    continue
                next_index = index + 1
                while next_index < len(children) and children[next_index].tag == f"{{{W}}}tbl":
                    next_index += 1
                if next_index >= len(children):
                    continue
                following = children[next_index]
                if following.tag != f"{{{W}}}p":
                    continue
                properties = _element(following, "w:pPr", 0)
                spacing = _ordered_element(properties, "w:spacing", PPR_ORDER)
                spacing.attrib.update({
                    f"{{{W}}}before": "120",
                    f"{{{W}}}after": "120",
                    f"{{{W}}}line": "360",
                    f"{{{W}}}lineRule": "auto",
                })
        _format_table_captions(document)
        _format_figures(document, available_width, available_height)
        _format_code_and_lists(document)
        _format_math_runs(document)
        _format_formulas(document, available_width)
        updated_document = ET.tostring(
            document, encoding="utf-8", xml_declaration=True
        )
        with tempfile.NamedTemporaryFile(
            dir=path.parent, suffix=".docx", delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
        try:
            with zipfile.ZipFile(temporary_path, "w") as destination:
                for item in source.infolist():
                    data = (
                        updated_document
                        if item.filename == document_part
                        else source.read(item.filename)
                    )
                    destination.writestr(item, data)
            temporary_path.chmod(path.stat().st_mode & 0o777)
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def update_docx_toc(docx: Path) -> int:
    """Refresh document indexes, save the DOCX, and return its LibreOffice page count."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice is None:
        raise RuntimeError("LibreOffice is required to update the DOCX table of contents.")
    java = shutil.which("java")
    if java is None:
        raise RuntimeError("Java 11 or newer is required to update the DOCX table of contents.")

    soffice_paths = [Path(soffice).resolve()]
    try:
        wrapper_lines = Path(soffice).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        wrapper_lines = []
    for line in wrapper_lines:
        try:
            words = shlex.split(line.strip())
        except ValueError:
            continue
        if len(words) > 1 and words[0] == "exec":
            wrapped_executable = Path(words[1])
            if wrapped_executable.is_file():
                soffice_paths.append(wrapped_executable.resolve())
                break

    java_directories = []
    for soffice_path in soffice_paths:
        java_directories.extend(
            (
                soffice_path.parent / "classes",
                soffice_path.parent.parent / "Resources" / "java",
                soffice_path.parent.parent / "ure" / "share" / "java",
                soffice_path.parent.parent / "URE" / "java",
            )
        )
    required_jars = ("juh.jar", "jurt.jar", "ridl.jar", "unoil.jar")
    java_directory = next(
        (
            directory
            for directory in java_directories
            if all((directory / jar).is_file() for jar in required_jars)
        ),
        None,
    )
    if java_directory is None:
        raise RuntimeError(
            "Could not locate LibreOffice UNO Java libraries needed to update the DOCX table of contents."
        )

    helper = Path(__file__).with_name("UpdateDocxToc.java")
    if not helper.is_file():
        raise FileNotFoundError(f"LibreOffice TOC helper not found: {helper}")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    with tempfile.TemporaryDirectory(prefix="kpi-docx-toc-") as directory:
        profile = (Path(directory) / "lo-profile").as_uri()
        accept = f"socket,host=127.0.0.1,port={port};urp;StarOffice.ServiceManager"
        command = [
            soffice,
            "--headless",
            "--nologo",
            "--nodefault",
            "--norestore",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile}",
            f"--accept={accept}",
        ]
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as log:
            office = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while True:
                    if office.poll() is not None:
                        log.seek(0)
                        details = log.read().strip()
                        raise RuntimeError(
                            "LibreOffice exited before its UNO service was ready."
                            + (f"\n{details}" if details else "")
                        )
                    try:
                        with socket.create_connection(
                            ("127.0.0.1", port), timeout=0.25
                        ):
                            break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise RuntimeError(
                                "Timed out waiting for LibreOffice's headless UNO service."
                            )
                        time.sleep(0.1)

                result = subprocess.run(
                    [
                        java,
                        "--class-path",
                        str(java_directory / "*"),
                        str(helper),
                        str(port),
                        str(docx.resolve()),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=300,
                )
                if result.returncode:
                    details = (result.stdout + result.stderr).strip()
                    raise RuntimeError(
                        "LibreOffice could not update the DOCX table of contents."
                        + (f"\n{details}" if details else "")
                    )
                page_count = re.search(r"(?m)^PAGE_COUNT=(\d+)$", result.stdout)
                if page_count is None:
                    details = (result.stdout + result.stderr).strip()
                    raise RuntimeError(
                        "LibreOffice did not report the DOCX page count."
                        + (f"\n{details}" if details else "")
                    )
                pages = int(page_count.group(1))
                print(f"Updated document indexes; {pages} pages.")
                try:
                    office.wait(timeout=30)
                except subprocess.TimeoutExpired as error:
                    raise RuntimeError(
                        "LibreOffice did not shut down after updating the table of contents."
                    ) from error
                if office.returncode:
                    log.seek(0)
                    details = log.read().strip()
                    raise RuntimeError(
                        f"LibreOffice exited with status {office.returncode} after updating the DOCX."
                        + (f"\n{details}" if details else "")
                    )
                return pages
            finally:
                if office.poll() is None:
                    office.terminate()
                    try:
                        office.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        office.kill()
                        office.wait()


def export_pdf(docx: Path, pdf: Path) -> None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice is None:
        raise RuntimeError(
            "LibreOffice is required for PDF export; install it or pass --no-pdf."
        )

    pdf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kpi-docx-pdf-") as directory:
        temporary = Path(directory)
        profile = (temporary / "lo-profile").as_uri()
        subprocess.run(
            [
                soffice,
                "--headless",
                f"-env:UserInstallation={profile}",
                "--convert-to",
                "pdf",
                "--outdir",
                str(temporary),
                str(docx),
            ],
            check=True,
            timeout=300,
        )
        converted = temporary / f"{docx.stem}.pdf"
        if not converted.is_file():
            raise RuntimeError(f"LibreOffice did not create the expected PDF: {converted}")
        shutil.copy2(converted, pdf)
