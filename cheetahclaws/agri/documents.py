from __future__ import annotations

import base64
import datetime as dt
import importlib.util
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

from .models import AgriError

MAX_TEXT_CHARS = 32 * 1024
MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_SHEETS = 10
MAX_ROWS = 10_000
MAX_COLUMNS = 100
MAX_CELLS = 100_000
PARSER_TIMEOUT = 20


def available(suffix: str) -> bool:
    packages = ("pypdf",) if suffix == ".pdf" else ("openpyxl", "defusedxml")
    return all(importlib.util.find_spec(name) is not None for name in packages)


def _add_segment(result: dict, raw: str, **locator) -> None:
    if not raw.strip():
        return
    label = f"PDF第{locator['page']}页" if "page" in locator else f"工作表{locator['sheet']} {locator['cell_range']}"
    text = f"[{label}]\n{raw}"
    size = len(result["text"]) + len(text) + (2 if result["text"] else 0)
    if size > MAX_TEXT_CHARS:
        raise AgriError("提取文本超过32K字符，请拆分文档后上传", code="document_too_large", status=413)
    result["text"] += ("\n\n" if result["text"] else "") + text
    result["segments"].append({"raw": raw, **locator})


def _pdf(data: bytes) -> dict:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise AgriError("PDF已加密，请先自行解密再上传", code="encrypted_document", status=422)
    if len(reader.pages) > MAX_PDF_PAGES:
        raise AgriError("PDF超过50页，请拆分后上传", code="document_too_large", status=413)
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
            raise AgriError("XLSX解压内容超限，请拆分文件", code="document_too_large", status=413)
        actual = 0
        for item in items:
            if item.flag_bits & 1:
                raise AgriError("XLSX已加密，请先自行解密", code="encrypted_document", status=422)
            with archive.open(item) as source:
                while chunk := source.read(64 * 1024):
                    actual += len(chunk)
                    if actual > MAX_ZIP_BYTES:
                        raise AgriError("XLSX实际解压内容超限", code="document_too_large", status=413)


def _xlsx(data: bytes) -> dict:
    from openpyxl import load_workbook

    _check_zip(data)
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    result = {"text": "", "segments": [], "processor": "xlsx_local", "status": "text_extracted"}
    count = 0
    try:
        if len(workbook.worksheets) > MAX_SHEETS:
            raise AgriError("XLSX超过10个工作表，请拆分文件", code="document_too_large", status=413)
        for sheet in workbook.worksheets:
            if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
                raise AgriError("工作表超过10000行或100列，请拆分文件", code="document_too_large", status=413)
            for row in sheet.iter_rows():
                cells = []
                coordinates = []
                for cell in row:
                    if cell.value is None:
                        continue
                    count += 1
                    if count > MAX_CELLS:
                        raise AgriError("XLSX有效单元格超过100000个", code="document_too_large", status=413)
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


def extract_document(filename: str, data: bytes) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix not in {".pdf", ".xlsx"}:
        raise AgriError("该附件不是PDF或XLSX", code="unsupported_document", status=415)
    if not available(suffix):
        raise AgriError("本地文档解析依赖尚未安装", code="document_not_ready", status=503)
    if not data or len(data) > 8 * 1024 * 1024:
        raise AgriError("文档内容为空或超过8MB", code="document_too_large", status=413)
    payload = json.dumps({"suffix": suffix, "data": base64.b64encode(data).decode("ascii")})
    command = [sys.executable, "-c", "from cheetahclaws.agri.documents import _worker; _worker()"]
    root = str(Path(__file__).resolve().parents[2])
    environment = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "PYTHONPATH": root,
                   "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                   "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
    try:
        process = subprocess.run(command, input=payload.encode(), stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=PARSER_TIMEOUT, env=environment)
    except subprocess.TimeoutExpired as exc:
        raise AgriError("本地文档解析超时，请拆分文件", code="document_timeout", status=422) from exc
    if process.returncode or len(process.stdout) > 1024 * 1024:
        raise AgriError("文档无效或解析资源超限", code="invalid_document", status=422)
    try:
        result = json.loads(process.stdout)
    except (ValueError, UnicodeDecodeError) as exc:
        raise AgriError("文档解析失败", code="invalid_document", status=422) from exc
    if "error" in result:
        raise AgriError(result["error"], code=result["code"], status=result["status"])
    return result


def _worker() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        request = json.loads(sys.stdin.buffer.read(12 * 1024 * 1024 + 1))
        data = base64.b64decode(request["data"], validate=True)
        result = _pdf(data) if request["suffix"] == ".pdf" else _xlsx(data)
    except AgriError as exc:
        result = {"error": exc.message, "code": exc.code, "status": exc.status}
    except ImportError:
        result = {"error": "受限文档解析环境不可用", "code": "document_not_ready", "status": 503}
    except Exception:
        result = {"error": "文档损坏、格式不符或解析资源超限", "code": "invalid_document", "status": 422}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
