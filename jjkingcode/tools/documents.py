"""受限本地 PDF/XLSX/DOCX/PPTX 字节解析，供 Web 附件和文件工具复用。"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
import base64
import datetime as dt
import hashlib
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import zipfile

from jjkingcode.common.media import MediaError


MAX_TEXT_CHARS = 128 * 1024
MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_PDF_PREVIEW_PAGES = 500
MAX_PDF_PREVIEW_BYTES = 32 * 1024 * 1024
MAX_SHEETS = 10
MAX_ROWS = 10_000
MAX_COLUMNS = 100
MAX_CELLS = 100_000
MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
MAX_REVIEW_CELLS = 128
MAX_CELL_LITERAL = 512
PARSER_TIMEOUT = 20
_parser_slots = threading.BoundedSemaphore(2)
_PDF_PAGE_CACHE: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
_PDF_PAGE_CACHE_MAX = 64
_pdf_cache_lock = threading.Lock()


def available(suffix: str) -> bool:
    if suffix == ".pdf":
        return any(importlib.util.find_spec(name) is not None for name in ("pymupdf", "pypdf"))
    packages = {
        ".xlsx": ("openpyxl", "defusedxml"),
        ".xls": ("xlrd",),
        ".docx": ("docx",),
        ".pptx": ("pptx",),
    }.get(suffix)
    return bool(packages) and all(importlib.util.find_spec(name) is not None for name in packages)


def _new_doc_result(processor: str) -> dict:
    return {
        "text": "",
        "segments": [],
        "processor": processor,
        "status": "text_extracted",
        "_parts": [],
        "_text_len": 0,
    }


def _finalize_doc_result(result: dict, *, empty_status: str) -> dict:
    parts = result.pop("_parts", None)
    result.pop("_text_len", None)
    if parts is not None:
        result["text"] = "\n\n".join(parts)
    if not result["text"]:
        result["status"] = empty_status
    return result


def _add_segment(result: dict, raw: str, **locator) -> None:
    if not raw.strip():
        return
    if "page" in locator:
        label = f"PDF第{locator['page']}页"
    elif "slide" in locator:
        label = f"幻灯片第{locator['slide']}页"
    elif "section" in locator:
        label = f"文档第{locator['section']}段"
    else:
        label = f"工作表{locator['sheet']} {locator['cell_range']}"
    text = f"[{label}]\n{raw}"
    parts = result.get("_parts")
    if parts is not None:
        cur_len = result.get("_text_len", 0)
        added = len(text) + (2 if parts else 0)
        if cur_len + added > MAX_TEXT_CHARS:
            raise MediaError(f"提取文本超过{MAX_TEXT_CHARS // 1024}K字符，请拆分文档后上传", code="document_too_large", status=413)
        parts.append(text)
        result["_text_len"] = cur_len + added
    else:
        if len(result["text"]) + len(text) + (2 if result["text"] else 0) > MAX_TEXT_CHARS:
            raise MediaError(f"提取文本超过{MAX_TEXT_CHARS // 1024}K字符，请拆分文档后上传", code="document_too_large", status=413)
        result["text"] += ("\n\n" if result["text"] else "") + text
    result["segments"].append({"raw": raw, **locator})


def _pdf(data: bytes) -> dict:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise MediaError("PDF已加密，请先自行解密再上传", code="encrypted_document")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise MediaError("PDF超过50页，请拆分后上传", code="document_too_large", status=413)
    result = _new_doc_result("pdf_local")
    for index, page in enumerate(reader.pages, 1):
        raw = page.extract_text(extraction_mode="layout") if page.get("/Contents") is not None else ""
        _add_segment(result, raw or "", page=index)
    return _finalize_doc_result(result, empty_status="needs_ocr")


def _check_zip(data: bytes, *, label: str = "XLSX", detect_formulas: bool = False) -> bool:
    has_formulas = False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            items = archive.infolist()
            if len(items) > 2000 or sum(item.file_size for item in items) > MAX_ZIP_BYTES:
                raise MediaError(f"{label}解压内容超限，请拆分文件", code="document_too_large", status=413)
            actual = 0
            for item in items:
                if item.flag_bits & 1:
                    raise MediaError(f"{label}已加密，请先自行解密", code="encrypted_document")
                scan_sheet = detect_formulas and not has_formulas and item.filename.startswith("xl/worksheets/") and item.filename.endswith(".xml")
                tail = b""
                with archive.open(item) as source:
                    while chunk := source.read(64 * 1024):
                        actual += len(chunk)
                        if actual > MAX_ZIP_BYTES:
                            raise MediaError(f"{label}实际解压内容超限", code="document_too_large", status=413)
                        if scan_sheet and not has_formulas:
                            window = tail + chunk
                            if b"<f>" in window or b"<f " in window or b":f>" in window or b":f " in window:
                                has_formulas = True
                            tail = chunk[-3:]
    except zipfile.BadZipFile as exc:
        raise MediaError(f"{label}文件损坏或不是有效的压缩包格式", code="invalid_document", status=422) from exc
    return has_formulas


def _markdown_table(
    rows_data: list[list[str]],
    *,
    max_rows: int = 200,
    max_cols: int = 32,
    total_rows: int | None = None,
) -> str:
    """Format table rows cleanly as a Markdown pipe table."""
    clipped_rows = rows_data[:max_rows]
    if not clipped_rows:
        return ""
    col_count = min(max((len(r) for r in clipped_rows), default=0), max_cols)
    if col_count == 0:
        return ""

    def _norm_cell(val: str) -> str:
        return " ".join(val.replace("|", "\\|").splitlines()).strip()

    formatted_rows = [
        [_norm_cell(row[c]) if c < len(row) else "" for c in range(col_count)]
        for row in clipped_rows
    ]
    lines = [
        "| " + " | ".join(formatted_rows[0]) + " |",
        "| " + " | ".join("---" for _ in range(col_count)) + " |",
    ]
    for row in formatted_rows[1:]:
        lines.append("| " + " | ".join(row) + " |")
    actual_total = total_rows if total_rows is not None else len(rows_data)
    if actual_total > max_rows:
        lines.append(f"... ({actual_total - max_rows} more rows truncated)")
    return "\n".join(lines)


def extract_docx_pages(
    data: bytes,
    *,
    page_chars: int = 4000,
    max_pages: int = MAX_PDF_PREVIEW_PAGES,
) -> list[str]:
    """Extract ordered paragraphs, headings, and Markdown tables from DOCX bytes."""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    _check_zip(data, label="DOCX")
    doc = Document(io.BytesIO(data))
    blocks: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag
        if tag.endswith("}p"):
            para = Paragraph(child, doc)
            text = (para.text or "").strip()
            if not text:
                continue
            style_name = (para.style.name if para.style and para.style.name else "").strip()
            if style_name.lower().startswith("heading"):
                suffix = style_name[len("heading"):].strip()
                if suffix.isdigit():
                    level = max(1, min(int(suffix), 6))
                    text = f"{'#' * level} {text}"
            blocks.append(text)
        elif tag.endswith("}tbl"):
            tbl = Table(child, doc)
            all_rows = tbl.rows
            rows_data = [[cell.text or "" for cell in itertools.islice(row.cells, 32)] for row in itertools.islice(all_rows, 200)]
            md = _markdown_table(rows_data, max_rows=200, max_cols=32, total_rows=len(all_rows))
            if md:
                blocks.append(md)

    if not blocks:
        return []

    pages: list[str] = []
    current_blocks: list[str] = []
    current_len = 0
    for block in blocks:
        added_len = len(block) + (2 if current_blocks else 0)
        if current_blocks and current_len + added_len > page_chars:
            pages.append("\n\n".join(current_blocks))
            if len(pages) >= max_pages:
                raise MediaError(f"DOCX超过{max_pages}页，请拆分后查看", code="document_too_large", status=413)
            current_blocks = [block]
            current_len = len(block)
        else:
            current_blocks.append(block)
            current_len += added_len
    if current_blocks:
        pages.append("\n\n".join(current_blocks))
    if len(pages) > max_pages:
        raise MediaError(f"DOCX超过{max_pages}页，请拆分后查看", code="document_too_large", status=413)
    return pages


def extract_pptx_slides(
    data: bytes,
    *,
    max_slides: int = MAX_PDF_PREVIEW_PAGES,
) -> list[dict]:
    """Extract ordered slides (title, text frames, tables, notes) from PPTX bytes."""
    from pptx import Presentation

    _check_zip(data, label="PPTX")
    prs = Presentation(io.BytesIO(data))
    total = len(prs.slides)
    if total > max_slides:
        raise MediaError(f"PPTX超过{max_slides}页，请拆分后查看", code="document_too_large", status=413)

    slides: list[dict] = []
    for index, slide in enumerate(prs.slides, 1):
        title_shape = None
        title = ""
        try:
            title_shape = slide.shapes.title
            if title_shape is not None and title_shape.has_text_frame:
                title = (title_shape.text_frame.text or "").strip()
        except Exception:
            title_shape = None

        parts: list[str] = [f"## 幻灯片 {index}: {title}" if title else f"## 幻灯片 {index}"]
        has_body = bool(title)
        for shape in slide.shapes:
            if title_shape is not None and shape == title_shape:
                continue
            if getattr(shape, "has_table", False):
                all_rows = shape.table.rows
                rows_data = [[cell.text or "" for cell in itertools.islice(row.cells, 20)] for row in itertools.islice(all_rows, 100)]
                md = _markdown_table(rows_data, max_rows=100, max_cols=20, total_rows=len(all_rows))
                if md:
                    parts.append(md)
                    has_body = True
            elif getattr(shape, "has_text_frame", False):
                lines: list[str] = []
                for p in shape.text_frame.paragraphs:
                    txt = (p.text or "").strip()
                    if not txt:
                        continue
                    level = getattr(p, "level", 0) or 0
                    lines.append(f"{'  ' * level}- {txt}" if level > 0 else txt)
                if lines:
                    parts.append("\n".join(lines))
                    has_body = True
        notes = ""
        if getattr(slide, "has_notes_slide", False):
            try:
                notes_tf = slide.notes_slide.notes_text_frame
                notes = (notes_tf.text or "").strip() if notes_tf else ""
            except Exception:
                notes = ""
        if notes:
            parts.append(f"[演讲者备注]\n{notes}")
            has_body = True

        slides.append({
            "slide": index,
            "title": title,
            "text": "\n\n".join(parts),
            "empty": not has_body,
        })
    return slides


def _docx(data: bytes) -> dict:
    pages = extract_docx_pages(data, max_pages=100)
    result = _new_doc_result("docx_local")
    for idx, page_text in enumerate(pages, 1):
        _add_segment(result, page_text, section=idx)
    return _finalize_doc_result(result, empty_status="empty_document")


def _pptx(data: bytes) -> dict:
    slides = extract_pptx_slides(data, max_slides=200)
    result = _new_doc_result("pptx_local")
    for slide in slides:
        _add_segment(result, slide["text"], slide=slide["slide"])
    return _finalize_doc_result(result, empty_status="empty_document")


def _preview_docx(data: bytes, page: int) -> dict:
    pages = extract_docx_pages(data)
    count = len(pages)
    if page < 1 or page > max(1, count):
        raise MediaError("文档页码不存在", code="invalid_document_page", status=400)
    text = pages[page - 1] if count else ""
    encoded = text.encode("utf-8")
    return {
        "kind": "document",
        "page": page,
        "page_count": count,
        "text": encoded[:256 * 1024].decode("utf-8", errors="ignore"),
        "status": "text_extracted" if text.strip() else "empty_document",
        "renderable": False,
        "truncated": len(encoded) > 256 * 1024,
    }


def _preview_pptx(data: bytes, page: int) -> dict:
    slides = extract_pptx_slides(data)
    count = len(slides)
    if page < 1 or page > max(1, count):
        raise MediaError("幻灯片页码不存在", code="invalid_document_page", status=400)
    slide = slides[page - 1] if count else None
    text = slide["text"] if slide else ""
    encoded = text.encode("utf-8")
    has_content = bool(slide and not slide["empty"])
    return {
        "kind": "document",
        "page": page,
        "page_count": count,
        "text": encoded[:256 * 1024].decode("utf-8", errors="ignore"),
        "status": "text_extracted" if has_content else "empty_document",
        "renderable": False,
        "truncated": len(encoded) > 256 * 1024,
    }


def _col_letter(index: int) -> str:
    letters = []
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def _format_xls_cell(cell, datemode: int):
    import xlrd

    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate_as_datetime(cell.value, datemode).isoformat()
        except Exception:
            return str(cell.value)
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return bool(cell.value)
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#ERR")
    if cell.ctype == xlrd.XL_CELL_NUMBER and isinstance(cell.value, float) and cell.value.is_integer():
        return int(cell.value)
    return cell.value


def _xls(data: bytes) -> dict:
    import xlrd

    wb = xlrd.open_workbook(file_contents=data, on_demand=True)
    result = _new_doc_result("xls_local")
    count = 0
    try:
        if wb.nsheets > MAX_SHEETS:
            raise MediaError("XLS超过10个工作表，请拆分文件", code="document_too_large", status=413)
        for s_idx in range(wb.nsheets):
            sheet = wb.sheet_by_index(s_idx)
            if sheet.nrows > MAX_ROWS or sheet.ncols > MAX_COLUMNS:
                raise MediaError("工作表超过10000行或100列，请拆分文件", code="document_too_large", status=413)
            for r_idx in range(sheet.nrows):
                cells, coordinates = [], []
                row_cells = sheet.row(r_idx)
                for c_idx, cell in enumerate(row_cells):
                    val = _format_xls_cell(cell, wb.datemode)
                    if val is None or val == "":
                        continue
                    count += 1
                    if count > MAX_CELLS:
                        raise MediaError("XLS有效单元格超过100000个", code="document_too_large", status=413)
                    coord = f"{_col_letter(c_idx + 1)}{r_idx + 1}"
                    cells.append(f"{coord}: {val}")
                    coordinates.append(coord)
                if cells:
                    _add_segment(result, " | ".join(cells), sheet=sheet.name,
                                 cell_range=f"{coordinates[0]}:{coordinates[-1]}")
    finally:
        wb.release_resources()
    return _finalize_doc_result(result, empty_status="empty_document")


def _preview_xls(data: bytes, sheet_name: str | None) -> dict:
    import xlrd

    wb = xlrd.open_workbook(file_contents=data, on_demand=True)
    try:
        sheets = wb.sheet_names()
        if len(sheets) > MAX_SHEETS:
            raise MediaError("XLS超过10个工作表，请下载原件", code="document_too_large", status=413)
        selected = sheet_name if sheet_name is not None else (sheets[0] if sheets else "")
        if selected not in sheets:
            raise MediaError("工作表不存在", code="invalid_document_sheet", status=400)
        sheet = wb.sheet_by_name(selected)
        if sheet.nrows > MAX_ROWS or sheet.ncols > MAX_COLUMNS:
            raise MediaError("工作表超过安全解析限制，请下载原件", code="document_too_large", status=413)
        width = min(sheet.ncols or 1, 32)
        result = {
            "kind": "workbook",
            "sheets": sheets,
            "sheet": selected,
            "columns": [_col_letter(index) for index in range(1, width + 1)],
            "rows": [],
            "truncated": sheet.nrows > 200 or sheet.ncols > 32,
        }
        size = 0
        for r_idx in range(min(sheet.nrows, 200)):
            row_cells = sheet.row_slice(r_idx, start_colx=0, end_colx=min(sheet.ncols, width))
            values = []
            for c_idx in range(width):
                val = _format_xls_cell(row_cells[c_idx], wb.datemode) if c_idx < len(row_cells) else None
                text = "" if val is None else str(val)
                result["truncated"] = result["truncated"] or len(text) > 1000
                values.append(text[:1000])
            size += len(json.dumps(values, ensure_ascii=False).encode("utf-8"))
            if size > 256 * 1024:
                result["truncated"] = True
                break
            result["rows"].append(values)
        return result
    finally:
        wb.release_resources()


def _format_xlsx_cell(cell, cached_value):
    """Prefer cached formula result when present; fallback to uncalculated formula marker."""
    value = cell.value
    if cell.data_type == "f":
        if cached_value is not None:
            value = cached_value
        else:
            return f"[公式未计算] {value}"
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    return value


def _xlsx(data: bytes) -> dict:
    from openpyxl import load_workbook
    has_formulas = _check_zip(data, detect_formulas=True)
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    values_wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False) if has_formulas else None
    result = _new_doc_result("xlsx_local")
    count = 0
    try:
        if len(workbook.worksheets) > MAX_SHEETS:
            raise MediaError("XLSX超过10个工作表，请拆分文件", code="document_too_large", status=413)
        for sheet in workbook.worksheets:
            if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
                raise MediaError("工作表超过10000行或100列，请拆分文件", code="document_too_large", status=413)
            cached_sheet = (
                values_wb[sheet.title]
                if values_wb is not None and sheet.title in values_wb.sheetnames
                else None
            )
            cached_rows = cached_sheet.iter_rows(values_only=True) if cached_sheet is not None else iter(())
            for row, cached_row in itertools.zip_longest(sheet.iter_rows(), cached_rows, fillvalue=()):
                if not row:
                    break
                cells, coordinates = [], []
                cached_tuple = cached_row or ()
                for col_idx, cell in enumerate(row):
                    if cell.value is None:
                        continue
                    count += 1
                    if count > MAX_CELLS:
                        raise MediaError("XLSX有效单元格超过100000个", code="document_too_large", status=413)
                    cached_val = cached_tuple[col_idx] if col_idx < len(cached_tuple) else None
                    value = _format_xlsx_cell(cell, cached_val)
                    cells.append(f"{cell.coordinate}: {value}")
                    coordinates.append(cell.coordinate)
                if cells:
                    _add_segment(result, " | ".join(cells), sheet=sheet.title,
                                 cell_range=f"{coordinates[0]}:{coordinates[-1]}")
    finally:
        workbook.close()
        if values_wb is not None:
            values_wb.close()
    return _finalize_doc_result(result, empty_status="empty_document")


def _open_pymupdf(data: bytes | None = None, file_path: str | None = None):
    import pymupdf
    if file_path is not None:
        return pymupdf.open(file_path)
    return pymupdf.open(stream=data, filetype="pdf")


def _preview_pdf(data: bytes | None, page: int, *, file_path: str | None = None) -> dict:
    if importlib.util.find_spec("pymupdf") is not None:
        doc = _open_pymupdf(data, file_path)
        try:
            if doc.is_encrypted:
                raise MediaError("PDF已加密，请先自行解密", code="encrypted_document")
            count = len(doc)
            if count > MAX_PDF_PREVIEW_PAGES:
                raise MediaError(f"PDF超过{MAX_PDF_PREVIEW_PAGES}页，当前仅提供原件下载", code="document_too_large", status=413)
            if page < 1 or page > max(1, count):
                raise MediaError("PDF页码不存在", code="invalid_document_page", status=400)
            text = doc[page - 1].get_text("text") if count else ""
            encoded = (text or "").encode("utf-8")
            return {
                "kind": "document",
                "page": page,
                "page_count": count,
                "text": encoded[:256 * 1024].decode("utf-8", errors="ignore"),
                "status": "text_extracted" if (text or "").strip() else "needs_ocr",
                "renderable": True,
                "truncated": len(encoded) > 256 * 1024,
            }
        finally:
            doc.close()

    from pypdf import PdfReader
    reader = PdfReader(file_path if file_path is not None else io.BytesIO(data))
    if reader.is_encrypted:
        raise MediaError("PDF已加密，请先自行解密", code="encrypted_document")
    count = len(reader.pages)
    if count > MAX_PDF_PREVIEW_PAGES:
        raise MediaError(f"PDF超过{MAX_PDF_PREVIEW_PAGES}页，当前仅提供原件下载", code="document_too_large", status=413)
    if page < 1 or page > max(1, count):
        raise MediaError("PDF页码不存在", code="invalid_document_page", status=400)
    current = reader.pages[page - 1] if count else None
    text = current.extract_text(extraction_mode="layout") if current is not None and current.get("/Contents") is not None else ""
    encoded = (text or "").encode("utf-8")
    return {"kind": "document", "page": page, "page_count": count,
            "text": encoded[:256 * 1024].decode("utf-8", errors="ignore"),
            "status": "text_extracted" if (text or "").strip() else "needs_ocr",
            "renderable": False,
            "truncated": len(encoded) > 256 * 1024}


def _render_pdf_page(data: bytes | None, page: int, *, file_path: str | None = None, dpi: int = 150) -> dict:
    if importlib.util.find_spec("pymupdf") is None:
        raise MediaError("PDF页面渲染依赖 pymupdf 未安装", code="document_not_ready", status=503)
    import pymupdf

    doc = _open_pymupdf(data, file_path)
    try:
        if doc.is_encrypted:
            raise MediaError("PDF已加密，请先自行解密", code="encrypted_document")
        count = len(doc)
        if count == 0:
            raise MediaError("PDF没有可渲染页面", code="invalid_document", status=422)
        if count > MAX_PDF_PREVIEW_PAGES:
            raise MediaError(f"PDF超过{MAX_PDF_PREVIEW_PAGES}页，当前仅提供原件下载", code="document_too_large", status=413)
        if page < 1 or page > count:
            raise MediaError("PDF页码不存在", code="invalid_document_page", status=400)
        clamped_dpi = max(72, min(int(dpi), 220))
        pdf_page = doc[page - 1]
        rect = pdf_page.rect
        longest = max(rect.width, rect.height, 1.0)
        scale = clamped_dpi / 72.0
        if longest * scale > 2400.0:
            scale = 2400.0 / longest
        pix = pdf_page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        png = pix.tobytes("png")
        return {"png": base64.b64encode(png).decode("ascii")}
    finally:
        doc.close()


def _preview_xlsx(data: bytes, sheet_name: str | None) -> dict:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    has_formulas = _check_zip(data, detect_formulas=True)
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    values_wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False) if has_formulas else None
    try:
        sheets = workbook.sheetnames
        if len(sheets) > MAX_SHEETS:
            raise MediaError("XLSX超过10个工作表，请下载原件", code="document_too_large", status=413)
        selected = sheet_name if sheet_name is not None else (sheets[0] if sheets else "")
        if selected not in sheets:
            raise MediaError("工作表不存在", code="invalid_document_sheet", status=400)
        sheet = workbook[selected]
        cached_sheet = values_wb[selected] if values_wb is not None and selected in values_wb.sheetnames else None
        if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
            raise MediaError("工作表超过安全解析限制，请下载原件", code="document_too_large", status=413)
        width = min(sheet.max_column or 32, 32)
        result = {"kind": "workbook", "sheets": sheets, "sheet": selected,
                  "columns": [get_column_letter(index) for index in range(1, width + 1)],
                  "rows": [], "truncated": (sheet.max_row or 0) > 200 or (sheet.max_column or 0) > 32}
        size = 0
        row_limit = min(sheet.max_row or 201, 201)
        raw_rows = sheet.iter_rows(max_row=row_limit, max_col=width)
        cached_rows = cached_sheet.iter_rows(max_row=row_limit, max_col=width, values_only=True) if cached_sheet is not None else iter(())
        for index, (row, cached_row) in enumerate(itertools.zip_longest(raw_rows, cached_rows, fillvalue=()), 1):
            if not row:
                break
            if index > 200:
                result["truncated"] = True
                break
            values = []
            cached_tuple = cached_row or ()
            for col_idx, cell in enumerate(row):
                cached_val = cached_tuple[col_idx] if col_idx < len(cached_tuple) else None
                value = _format_xlsx_cell(cell, cached_val)
                text = "" if value is None else str(value)
                result["truncated"] = result["truncated"] or len(text) > 1000
                values.append(text[:1000])
            size += len(json.dumps(values, ensure_ascii=False).encode("utf-8"))
            if size > 256 * 1024:
                result["truncated"] = True
                break
            result["rows"].append(values)
        return result
    finally:
        workbook.close()
        if values_wb is not None:
            values_wb.close()


def extract_document(filename: str, data: bytes) -> dict:
    return _document_process(filename, data, mode="extract")


def preview_document(filename: str, data: bytes | None = None, *, page: int = 1,
                     sheet: str | None = None, file_path: str | Path | None = None) -> dict:
    if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= MAX_PDF_PREVIEW_PAGES:
        raise MediaError("PDF页码无效", code="invalid_document_page", status=400)
    if sheet is not None and (not isinstance(sheet, str) or not 1 <= len(sheet) <= 100):
        raise MediaError("工作表名称无效", code="invalid_document_sheet", status=400)
    return _document_process(filename, data, mode="preview", page=page, sheet=sheet, file_path=file_path)


def render_pdf_page_png(filename: str, data: bytes | None = None, *, page: int = 1,
                        dpi: int = 150, sha256: str | None = None,
                        file_path: str | Path | None = None) -> bytes:
    if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= MAX_PDF_PREVIEW_PAGES:
        raise MediaError("PDF页码无效", code="invalid_document_page", status=400)
    clamped_dpi = max(72, min(int(dpi), 220))
    cache_key: tuple[str, int, int] | None = None
    if sha256:
        cache_key = (sha256, page, clamped_dpi)
    elif data is not None:
        cache_key = (hashlib.sha256(data).hexdigest(), page, clamped_dpi)
    if cache_key is not None:
        with _pdf_cache_lock:
            cached = _PDF_PAGE_CACHE.get(cache_key)
            if cached is not None:
                _PDF_PAGE_CACHE.move_to_end(cache_key)
                return cached
    result = _document_process(filename, data, mode="pdf_page", page=page,
                               options={"dpi": clamped_dpi}, file_path=file_path)
    png = base64.b64decode(result["png"], validate=True)
    if cache_key is not None:
        with _pdf_cache_lock:
            _PDF_PAGE_CACHE[cache_key] = png
            _PDF_PAGE_CACHE.move_to_end(cache_key)
            while len(_PDF_PAGE_CACHE) > _PDF_PAGE_CACHE_MAX:
                _PDF_PAGE_CACHE.popitem(last=False)
    return png


def _review_cell(address, cell):
    from openpyxl.cell.cell import MergedCell

    value = cell.value
    editable = not isinstance(cell, MergedCell) and cell.data_type not in {'f', 'e'} and (
        value is None or isinstance(value, (str, bool, int, float)))
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        value = value.isoformat()
    elif cell.data_type == 'f':
        value = '[公式未计算] ' + str(value)
    elif value is not None and not isinstance(value, (str, bool, int, float)):
        value = '[不支持的单元格类型]'
    if isinstance(value, str) and len(value) > MAX_CELL_LITERAL:
        value, editable = value[:MAX_CELL_LITERAL] + '…', False
    return {**address, 'value': value, 'editable': editable}


def _review_xlsx(data: bytes, cells: list[dict], *, change: dict | None = None) -> dict:
    """Read addressed cells or rewrite one literal in a copy of a plain workbook."""
    from openpyxl import load_workbook
    from openpyxl.utils.cell import coordinate_to_tuple
    _check_zip(data)
    workbook = load_workbook(io.BytesIO(data), read_only=change is None, data_only=False, keep_links=False)
    try:
        if len(workbook.worksheets) > MAX_SHEETS:
            raise MediaError("工作簿超出审阅范围", code="document_too_large", status=413)
        if change is not None:
            # openpyxl clears formula caches when rewriting a workbook. Refuse
            # rather than changing other inputs that a script may depend on.
            total = 0
            for sheet in workbook.worksheets:
                total += (sheet.max_row or 0) * (sheet.max_column or 0)
                if sheet.max_row > MAX_ROWS or sheet.max_column > MAX_COLUMNS or total > MAX_CELLS:
                    raise MediaError("工作簿超出审阅范围", code="document_too_large", status=413)
                if any(item.data_type == 'f' for row in sheet.iter_rows() for item in row):
                    raise MediaError("含公式的工作簿不能在线纠错；请提供纯数值或文本副本", code="review_formula_workbook", status=409)
        sheets = set(workbook.sheetnames)
        targets = defaultdict(dict)
        for index, address in enumerate(cells):
            name, location = address['sheet'], address['cell']
            if name not in sheets:
                raise MediaError("引用的工作表不存在", code="review_invalid_cell", status=409)
            sheet = workbook[name]
            row, col = coordinate_to_tuple(location)
            if row > min(sheet.max_row or 0, MAX_ROWS) or col > min(sheet.max_column or 0, MAX_COLUMNS):
                raise MediaError("引用单元格不在工作表数据范围内", code="review_invalid_cell", status=409)
            targets[name].setdefault(row, {}).setdefault(col, []).append(index)
        if change is None:
            # A ReadOnlyWorksheet.cell() call would reparse the sheet XML for
            # every requested coordinate. Read the covered range once per sheet.
            result = [None] * len(cells)
            for name, rows in targets.items():
                first, last = min(rows), max(rows)
                columns = {col for row in rows.values() for col in row}
                left, right = min(columns), max(columns)
                values = workbook[name].iter_rows(min_row=first, max_row=last, min_col=left, max_col=right)
                for row, row_cells in enumerate(values, first):
                    for col, positions in rows.get(row, {}).items():
                        for index in positions:
                            result[index] = _review_cell(cells[index], row_cells[col - left])
            from openpyxl.cell.read_only import EMPTY_CELL

            return {'cells': [value if value is not None else _review_cell(cells[index], EMPTY_CELL)
                              for index, value in enumerate(result)]}
        row, col = coordinate_to_tuple(cells[0]['cell'])
        cell = workbook[cells[0]['sheet']].cell(row, col)
        original = _review_cell(cells[0], cell)
        if not original['editable']:
            raise MediaError("此单元格不是可编辑的字面值", code="review_invalid_cell", status=409)
        cell.value = change['value']
        if isinstance(cell.value, str):
            cell.data_type = 's'  # Never turn user text into an Excel formula or error.
        output = io.BytesIO()
        workbook.save(output)
        if output.tell() > MAX_DOCUMENT_BYTES:
            raise MediaError(f"修改后的工作簿超过{MAX_DOCUMENT_BYTES // (1024 * 1024)}MB", code="document_too_large", status=413)
        return {'cells': [original], 'data': base64.b64encode(output.getvalue()).decode('ascii')}
    finally:
        workbook.close()


def workbook_review(data: bytes, cells: list[dict], *, change: dict | None = None) -> dict:
    if not 1 <= len(cells) <= MAX_REVIEW_CELLS or change is not None and len(cells) != 1:
        raise ValueError('Invalid workbook review address count')
    result = _document_process('review.xlsx', data, mode='review', options={'cells': cells, 'change': change})
    if change is not None:
        result['data'] = base64.b64decode(result['data'], validate=True)
    return result


def _document_process(filename: str, data: bytes | None, *, mode: str, page=1,
                      sheet=None, options=None, file_path: str | Path | None = None) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix not in {".pdf", ".xlsx", ".xls", ".docx", ".pptx"}:
        raise MediaError("该附件不是PDF、XLSX、XLS、DOCX或PPTX", code="unsupported_document", status=415)
    if not available(suffix):
        raise MediaError("本地文档解析依赖尚未安装", code="document_not_ready", status=503)
    byte_cap = MAX_PDF_PREVIEW_BYTES if (suffix == ".pdf" and mode in {"preview", "pdf_page"}) else MAX_DOCUMENT_BYTES
    resolved_path: str | None = None
    temp_path: Path | None = None
    if file_path is not None:
        p = Path(file_path)
        if not p.is_file():
            raise MediaError("文档不存在或不可读取", code="file_not_found", status=404)
        size = p.stat().st_size
        if size <= 0 or size > byte_cap:
            cap_mb = byte_cap // (1024 * 1024)
            raise MediaError(f"文档内容为空或超过{cap_mb}MB", code="document_too_large", status=413)
        resolved_path = str(p)
    else:
        if not data or len(data) > byte_cap:
            cap_mb = byte_cap // (1024 * 1024)
            raise MediaError(f"文档内容为空或超过{cap_mb}MB", code="document_too_large", status=413)
        if len(data) > 6 * 1024 * 1024 or (suffix == ".pdf" and mode == "pdf_page"):
            fd, raw_tmp = tempfile.mkstemp(prefix="jj_doc_", suffix=suffix)
            os.close(fd)
            temp_path = Path(raw_tmp)
            temp_path.write_bytes(data)
            resolved_path = str(temp_path)

    if not _parser_slots.acquire(blocking=False):
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise MediaError("本地文档解析正在处理其他文件，请稍后重试", code="document_busy", status=503)
    try:
        payload_dict = {
            "suffix": suffix,
            "mode": mode,
            "page": page,
            "sheet": sheet,
            "options": options,
        }
        if resolved_path is not None:
            payload_dict["file_path"] = resolved_path
        else:
            payload_dict["data"] = base64.b64encode(data).decode("ascii")
        payload = json.dumps(payload_dict, allow_nan=False)
        environment = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8",
                       "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
                       "JJKINGCODE_DISABLE_PLUGINS": "1", "PYTHON_DOTENV_DISABLED": "1",
                       "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
        try:
            process = subprocess.run([sys.executable, str(Path(__file__).resolve())], input=payload.encode(),
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=PARSER_TIMEOUT, env=environment)
        except subprocess.TimeoutExpired as exc:
            raise MediaError("本地文档解析超时，请拆分文件", code="document_timeout") from exc
    finally:
        _parser_slots.release()
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    if mode == "review" and (options or {}).get("change") is not None:
        output_limit = ((MAX_DOCUMENT_BYTES * 4) // 3) + 1024 * 1024
    elif mode == "pdf_page":
        output_limit = 12 * 1024 * 1024
    else:
        output_limit = 1024 * 1024
    if process.returncode or len(process.stdout) > output_limit:
        raise MediaError("文档无效或解析资源超限", code="invalid_document")
    try:
        result = json.loads(process.stdout)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MediaError("文档解析失败", code="invalid_document") from exc
    if not isinstance(result, dict):
        raise MediaError("文档解析返回格式无效", code="invalid_document")
    if "error" in result:
        raise MediaError(result["error"], code=result["code"], status=result["status"])
    return result


def _worker() -> None:
    try:
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
            resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        except (ImportError, AttributeError, OSError, ValueError):
            pass
        request = json.loads(sys.stdin.buffer.read(12 * 1024 * 1024 + 1))
        file_path = request.get("file_path")
        mode = request.get("mode")
        suffix = request.get("suffix", "")
        if file_path is not None:
            data = None if (suffix == ".pdf" and mode in {"preview", "pdf_page"}) else Path(file_path).read_bytes()
        else:
            data = base64.b64decode(request["data"], validate=True)
        if mode == "pdf_page":
            opts = request.get("options") or {}
            result = _render_pdf_page(data, request["page"], file_path=file_path, dpi=opts.get("dpi", 150))
        elif mode == "preview":
            suffix = request["suffix"]
            if suffix == ".pdf":
                result = _preview_pdf(data, request["page"], file_path=file_path)
            elif suffix == ".xlsx":
                result = _preview_xlsx(data, request.get("sheet"))
            elif suffix == ".xls":
                result = _preview_xls(data, request.get("sheet"))
            elif suffix == ".docx":
                result = _preview_docx(data, request["page"])
            else:
                result = _preview_pptx(data, request["page"])
        elif mode == "review":
            result = _review_xlsx(data, **request['options'])
        else:
            suffix = request["suffix"]
            if suffix == ".pdf":
                result = _pdf(data)
            elif suffix == ".xlsx":
                result = _xlsx(data)
            elif suffix == ".xls":
                result = _xls(data)
            elif suffix == ".docx":
                result = _docx(data)
            else:
                result = _pptx(data)
    except MediaError as exc:
        result = {"error": exc.message, "code": exc.code, "status": exc.status}
    except ImportError:
        result = {"error": "受限文档解析环境不可用", "code": "document_not_ready", "status": 503}
    except Exception:
        result = {"error": "文档损坏、格式不符或解析资源超限", "code": "invalid_document", "status": 422}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    _worker()
