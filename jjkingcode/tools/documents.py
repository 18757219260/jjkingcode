"""受限本地 PDF/XLSX 字节解析，供 Web 附件和文件工具复用。"""
from __future__ import annotations

import base64
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import zipfile

from jjkingcode.common.media import MediaError


MAX_TEXT_CHARS = 32 * 1024
MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_SHEETS = 10
MAX_ROWS = 10_000
MAX_COLUMNS = 100
MAX_CELLS = 100_000
PARSER_TIMEOUT = 20
_parser_slots = threading.BoundedSemaphore(2)


def available(suffix: str) -> bool:
    packages = {".pdf": ("pypdf",), ".xlsx": ("openpyxl", "defusedxml")}.get(suffix)
    return bool(packages) and all(importlib.util.find_spec(name) is not None for name in packages)


def _add_segment(result: dict, raw: str, **locator) -> None:
    if not raw.strip():
        return
    label = f"PDF第{locator['page']}页" if "page" in locator else f"工作表{locator['sheet']} {locator['cell_range']}"
    text = f"[{label}]\n{raw}"
    if len(result["text"]) + len(text) + (2 if result["text"] else 0) > MAX_TEXT_CHARS:
        raise MediaError("提取文本超过32K字符，请拆分文档后上传", code="document_too_large", status=413)
    result["text"] += ("\n\n" if result["text"] else "") + text
    result["segments"].append({"raw": raw, **locator})


def _pdf(data: bytes) -> dict:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise MediaError("PDF已加密，请先自行解密再上传", code="encrypted_document")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise MediaError("PDF超过50页，请拆分后上传", code="document_too_large", status=413)
    result = {"text": "", "segments": [], "processor": "pdf_local", "status": "text_extracted"}
    for index, page in enumerate(reader.pages, 1):
        raw = page.extract_text(extraction_mode="layout") if page.get("/Contents") is not None else ""
        _add_segment(result, raw or "", page=index)
    if not result["text"]:
        result["status"] = "needs_ocr"
    return result


def _check_zip(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        items = archive.infolist()
        if len(items) > 2000 or sum(item.file_size for item in items) > MAX_ZIP_BYTES:
            raise MediaError("XLSX解压内容超限，请拆分文件", code="document_too_large", status=413)
        actual = 0
        for item in items:
            if item.flag_bits & 1:
                raise MediaError("XLSX已加密，请先自行解密", code="encrypted_document")
            with archive.open(item) as source:
                while chunk := source.read(64 * 1024):
                    actual += len(chunk)
                    if actual > MAX_ZIP_BYTES:
                        raise MediaError("XLSX实际解压内容超限", code="document_too_large", status=413)


def _xlsx(data: bytes) -> dict:
    from openpyxl import load_workbook
    _check_zip(data)
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    result = {"text": "", "segments": [], "processor": "xlsx_local", "status": "text_extracted"}
    count = 0
    try:
        if len(workbook.worksheets) > MAX_SHEETS:
            raise MediaError("XLSX超过10个工作表，请拆分文件", code="document_too_large", status=413)
        for sheet in workbook.worksheets:
            if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
                raise MediaError("工作表超过10000行或100列，请拆分文件", code="document_too_large", status=413)
            for row in sheet.iter_rows():
                cells, coordinates = [], []
                for cell in row:
                    if cell.value is None:
                        continue
                    count += 1
                    if count > MAX_CELLS:
                        raise MediaError("XLSX有效单元格超过100000个", code="document_too_large", status=413)
                    value = cell.value
                    if isinstance(value, (dt.date, dt.datetime, dt.time)):
                        value = value.isoformat()
                    elif cell.data_type == "f":
                        value = f"[公式未计算] {value}"
                    cells.append(f"{cell.coordinate}: {value}")
                    coordinates.append(cell.coordinate)
                if cells:
                    _add_segment(result, " | ".join(cells), sheet=sheet.title,
                                 cell_range=f"{coordinates[0]}:{coordinates[-1]}")
    finally:
        workbook.close()
    if not result["text"]:
        result["status"] = "empty_document"
    return result


def _preview_pdf(data: bytes, page: int) -> dict:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise MediaError("PDF已加密，请先自行解密", code="encrypted_document")
    count = len(reader.pages)
    if count > MAX_PDF_PAGES:
        raise MediaError("PDF超过50页，当前仅提供原件下载", code="document_too_large", status=413)
    if page < 1 or page > max(1, count):
        raise MediaError("PDF页码不存在", code="invalid_document_page", status=400)
    current = reader.pages[page - 1] if count else None
    text = current.extract_text(extraction_mode="layout") if current is not None and current.get("/Contents") is not None else ""
    encoded = (text or "").encode("utf-8")
    return {"kind": "document", "page": page, "page_count": count,
            "text": encoded[:256 * 1024].decode("utf-8", errors="ignore"),
            "status": "text_extracted" if (text or "").strip() else "needs_ocr",
            "truncated": len(encoded) > 256 * 1024}


def _preview_xlsx(data: bytes, sheet_name: str | None) -> dict:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    _check_zip(data)
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        sheets = workbook.sheetnames
        if len(sheets) > MAX_SHEETS:
            raise MediaError("XLSX超过10个工作表，请下载原件", code="document_too_large", status=413)
        selected = sheet_name if sheet_name is not None else (sheets[0] if sheets else "")
        if selected not in sheets:
            raise MediaError("工作表不存在", code="invalid_document_sheet", status=400)
        sheet = workbook[selected]
        if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
            raise MediaError("工作表超过安全解析限制，请下载原件", code="document_too_large", status=413)
        width = min(sheet.max_column or 32, 32)
        result = {"kind": "workbook", "sheets": sheets, "sheet": selected,
                  "columns": [get_column_letter(index) for index in range(1, width + 1)],
                  "rows": [], "truncated": (sheet.max_row or 0) > 200 or (sheet.max_column or 0) > 32}
        size = 0
        for index, row in enumerate(sheet.iter_rows(max_row=min(sheet.max_row or 201, 201), max_col=width), 1):
            if index > 200:
                result["truncated"] = True
                break
            values = []
            for cell in row:
                value = cell.value
                if isinstance(value, (dt.date, dt.datetime, dt.time)):
                    value = value.isoformat()
                elif cell.data_type == "f":
                    value = f"[公式未计算] {value}"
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


def extract_document(filename: str, data: bytes) -> dict:
    return _document_process(filename, data, mode="extract")


def preview_document(filename: str, data: bytes, *, page: int = 1, sheet: str | None = None) -> dict:
    if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= MAX_PDF_PAGES:
        raise MediaError("PDF页码无效", code="invalid_document_page", status=400)
    if sheet is not None and (not isinstance(sheet, str) or not 1 <= len(sheet) <= 100):
        raise MediaError("工作表名称无效", code="invalid_document_sheet", status=400)
    return _document_process(filename, data, mode="preview", page=page, sheet=sheet)


def _document_process(filename: str, data: bytes, *, mode: str, page=1, sheet=None) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix not in {".pdf", ".xlsx"}:
        raise MediaError("该附件不是PDF或XLSX", code="unsupported_document", status=415)
    if not available(suffix):
        raise MediaError("本地文档解析依赖尚未安装", code="document_not_ready", status=503)
    if not data or len(data) > 8 * 1024 * 1024:
        raise MediaError("文档内容为空或超过8MB", code="document_too_large", status=413)
    if not _parser_slots.acquire(blocking=False):
        raise MediaError("本地文档解析正在处理其他文件，请稍后重试", code="document_busy", status=503)
    try:
        payload = json.dumps({"suffix": suffix, "data": base64.b64encode(data).decode("ascii"),
                              "mode": mode, "page": page, "sheet": sheet})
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
    if process.returncode or len(process.stdout) > 1024 * 1024:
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
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        request = json.loads(sys.stdin.buffer.read(12 * 1024 * 1024 + 1))
        data = base64.b64decode(request["data"], validate=True)
        if request.get("mode") == "preview":
            result = _preview_pdf(data, request["page"]) if request["suffix"] == ".pdf" else _preview_xlsx(data, request.get("sheet"))
        else:
            result = _pdf(data) if request["suffix"] == ".pdf" else _xlsx(data)
    except MediaError as exc:
        result = {"error": exc.message, "code": exc.code, "status": exc.status}
    except ImportError:
        result = {"error": "受限文档解析环境不可用", "code": "document_not_ready", "status": 503}
    except Exception:
        result = {"error": "文档损坏、格式不符或解析资源超限", "code": "invalid_document", "status": 422}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    _worker()
