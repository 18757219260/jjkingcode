"""file.py — Unified file system, document, spreadsheet, image, and geospatial tool engine.

Progressive disclosure with lazy imports for heavy dependencies (rasterio, shapefile, pymupdf, PIL, openpyxl).
"""
from __future__ import annotations

import base64
import codecs
import csv
import difflib
import hashlib
import heapq
import io
import os
import stat
import warnings
from itertools import islice
from pathlib import Path

from jjkingcode.common.media import IMAGE_EXTENSIONS
from jjkingcode.voice.stt import PURE_AUDIO_EXTENSIONS as _AUDIO_EXTS
from jjkingcode.core import runtime
import jjkingcode.tools.file_state as file_state
from jjkingcode.tools.documents import extract_document  # noqa: F401
from jjkingcode.tools.registry import ToolOutcome

# ── Budgets & Constants ───────────────────────────────────────────────────

_LINE_SCAN_BYTES = 8 * 1024
_DEFAULT_READ_MAX_BYTES = 256 * 1024
_DEFAULT_READ_SCAN_MAX_BYTES = 2 * 1024 * 1024
_DEFAULT_READ_MAX_OUTPUT_CHARS = 50_000

_DEFAULT_PDF_MAX_FILE_BYTES = 32 * 1024 * 1024
_DEFAULT_SUMMARIZE_MAX_INPUT_BYTES = 16 * 1024 * 1024
_DEFAULT_SUMMARIZE_CHUNK_OUTPUT_CHARS = 8_000
_DEFAULT_SUMMARIZE_REDUCE_INPUT_CHARS = 200_000

_TOKENS_PER_CHAR = 1 / 2.8   # matches compaction.estimate_tokens
_SUMMARIZE_RESERVED_TOKENS = 8500   # system + template + output cap + safety
_SUMMARIZE_MIN_CHUNK_TOKENS = 2000

# First layer: formats handled directly by dedicated internal readers
_RASTER_EXTS = frozenset({".tif", ".tiff", ".geotiff", ".dem", ".hgt"})
_VECTOR_EXTS = frozenset({".shp", ".gpkg", ".geojson", ".gdb", ".kml", ".gpx"})
_SPREADSHEET_EXTS = frozenset({".xlsx", ".xls", ".csv", ".tsv"})
_IMAGE_EXTS = IMAGE_EXTENSIONS

# Second layer: formats blocked with actionable error guiding to Bash
_PURE_BINARY_EXTS = {
    # Shapefile ancillary indices & attributes
    ".shx", ".dbf",
    # Remaining columnar format without built-in reader
    ".feather",
    # Databases
    ".db", ".sqlite", ".sqlite3",
    # Non-zip archives
    ".tar", ".gz", ".tgz", ".7z", ".bz2", ".rar", ".xz",
    # Legacy office binaries
    ".doc", ".ppt",
    # Video containers & icons (pure audio is handled directly by _route_audio)
    ".ico", ".mp4", ".mov", ".avi", ".mkv",
    # Bytecode, compiled binaries & serialization risks
    ".pyc", ".pyo", ".class", ".wasm", ".pkl", ".so", ".dll", ".dylib", ".exe", ".bin",
}

_TEXT_CHARS = bytearray({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)) - {0x7f})


# ── File System & Diff Helpers ────────────────────────────────────────────

def generate_unified_diff(old: str, new: str, filename: str, context_lines: int = 3) -> str:
    if old == new:
        return ""
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    diff = difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"a/{filename}", tofile=f"b/{filename}",
        n=context_lines,
    )
    return "".join(diff)


def maybe_truncate_diff(diff_text: str, max_lines: int = 80) -> str:
    lines = diff_text.splitlines()
    if len(lines) <= max_lines:
        return diff_text
    shown = lines[:max_lines]
    remaining = len(lines) - max_lines
    return "\n".join(shown) + f"\n\n[... {remaining} more lines ...]"


# ── Actionable Error Feedback & Binary Probe ──────────────────────────────

def _actionable_binary_error(p: Path, /, **_) -> ToolOutcome:
    """Generate explicit actionable error guiding model to Bash in ReAct loop."""
    ext = p.suffix.lower()
    if ext in (".db", ".sqlite", ".sqlite3"):
        hint = f"Use `Bash` with `sqlite3 \"{p}\" \".tables\"` or `sqlite3 \"{p}\" \".schema\"` to inspect tables."
    elif ext in (".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"):
        hint = f"Use `Bash` with `tar -tvf \"{p}\"` (or `unzip -l` / `7z l`) to list archive contents."
    elif ext in (".doc", ".ppt"):
        target_ext = ".docx" if ext == ".doc" else ".pptx"
        hint = f"Legacy {ext} binary requires conversion; use `Bash` with `libreoffice --headless --convert-to {target_ext.lstrip('.')} \"{p}\"` or Python tools."
    elif ext in (".parquet", ".feather"):
        hint = "Use `Bash` to run a one-line Python script (pandas/pyarrow) to inspect schema and shapes."
    elif ext in (".nc", ".hdf", ".h5"):
        hint = f"Use `Bash` with `ncdump -h \"{p}\"` or Python (`xarray`/`h5py`/`netCDF4`) to inspect dimensions and variables."
    elif ext in (".shx", ".dbf"):
        shp_candidate = p.with_suffix(".shp")
        hint = f"Pass the main `{shp_candidate.name}` file to `Read(file_path='{shp_candidate}')` instead of `{p.name}`."
    elif ext in (".mp4", ".mov", ".avi", ".mkv"):
        hint = (
            f"Video container detected. To transcribe its audio track, extract audio with `Bash` "
            f"(`ffmpeg -y -i \"{p}\" -vn -ac 1 -ar 16000 -c:a aac \"/tmp/{p.stem}.m4a\"`) "
            f"and then call `Read` on the extracted audio file."
        )
    else:
        hint = "Use `Bash` (e.g., `file`, `stat`, or a dedicated CLI/Python script) if you need to inspect metadata."

    return ToolOutcome(
        f"Error: '{ext or p.name}' is a binary file. Do not use Read directly. "
        f"{hint} (Pass force=True only if you intentionally need raw decoded bytes).",
        "error",
        "binary_file",
    )


def _is_binary_bytes(chunk: bytes) -> bool:
    """1KB dynamic probe: checks null bytes, control character density, and bad UTF-8 ratio."""
    if not chunk:
        return False
    if b"\x00" in chunk:
        return True
    non_text = len(chunk.translate(None, _TEXT_CHARS))
    decoded = codecs.getincrementaldecoder("utf-8")("replace").decode(chunk, final=False)
    bad_utf8 = decoded.count("\ufffd")
    return ((non_text + bad_utf8 * 2) / len(chunk)) > 0.30


# ── Bounded Line-Numbered Text Slicer ─────────────────────────────────────

def _skip_lines(handle, count: int, budget: int) -> tuple[int, bool]:
    """Return bytes skipped and whether the scan budget cut a line short."""
    scanned = 0
    while scanned < budget:
        block = handle.read(min(_LINE_SCAN_BYTES, budget - scanned))
        if not block:
            break
        # A CR on the block boundary may be the first half of CRLF.
        if block.endswith(b"\r") and scanned + len(block) < budget:
            following = handle.read(1)
            if following == b"\n":
                block += following
            elif following:
                handle.seek(-1, 1)
        breaks = block.count(b"\n")
        if b"\r" in block:
            breaks += block.count(b"\r") - block.count(b"\r\n")
        if breaks >= count:
            end = sum(map(len, islice(block.splitlines(keepends=True), count)))
            scanned += end
            handle.seek(scanned)
            return scanned, scanned == budget and block[end - 1] == 13
        count -= breaks
        scanned += len(block)
        if scanned == budget:
            return scanned, not block.endswith(b"\n")
    return scanned, False


def _read_logical_line(handle, capture_bytes: int, scan_remaining: int):
    """Read one newline-preserving binary line with strict byte budgets."""
    chunks: list[bytes] = []
    scanned = 0

    while True:
        remaining = scan_remaining - scanned
        if remaining <= 0:
            return b"".join(chunks), False, False, scanned, False, True
        capture_remaining = capture_bytes - scanned
        if capture_remaining <= 0:
            return b"".join(chunks), False, False, scanned, True, False

        request_bytes = min(_LINE_SCAN_BYTES, remaining, capture_remaining)
        piece = handle.readline(request_bytes)
        if not piece:
            return b"".join(chunks), scanned > 0, True, scanned, False, False

        # Binary readline handles LF and CRLF but not a standalone CR.
        cr_index = piece.find(b"\r")
        probe_cr = cr_index == len(piece) - 1
        if cr_index >= 0 and not probe_cr and piece[cr_index + 1] != 10:
            handle.seek(cr_index + 1 - len(piece), 1)
            piece = piece[:cr_index + 1]
        chunks.append(piece)
        scanned += len(piece)

        if cr_index >= 0 or piece.endswith(b"\n"):
            if probe_cr:
                can_probe = scanned < min(scan_remaining, capture_bytes)
                if can_probe:
                    next_byte = handle.read(1)
                    if next_byte == b"\n":
                        chunks.append(next_byte)
                        scanned += 1
                    elif next_byte:
                        handle.seek(-1, 1)
                else:
                    return (
                        b"".join(chunks), False, False, scanned,
                        scanned >= capture_bytes,
                        scanned >= scan_remaining,
                    )
            return b"".join(chunks), True, False, scanned, False, False

        if scanned >= capture_bytes:
            return b"".join(chunks), False, False, scanned, True, False
        if scanned >= scan_remaining:
            return b"".join(chunks), False, False, scanned, False, True


def _with_stop_marker(rendered: list[str], marker: str, output_limit: int) -> str:
    """Add a stop marker without letting it exceed the configured output cap."""
    marker = marker[:output_limit]
    if not rendered:
        return marker
    visible = "".join(rendered)
    return visible[:max(0, output_limit - len(marker))] + marker


def _read_text_slice(
    p: Path, /,
    limit: int | None = None,
    offset: int | None = None,
    max_bytes: int = _DEFAULT_READ_MAX_BYTES,
    scan_max_bytes: int = _DEFAULT_READ_SCAN_MAX_BYTES,
    max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS,
    force: bool = False,
    _capture_file_version: bool = False,
    **_,
) -> str | ToolOutcome:
    """Execute 1KB probe and stream line-numbered text slice in a single file handle."""
    try:
        start = max(0, int(offset or 0))
        line_limit = int(limit) if limit else None
        byte_limit = max(1, int(max_bytes or _DEFAULT_READ_MAX_BYTES))
        scan_limit = max(1, int(scan_max_bytes or _DEFAULT_READ_SCAN_MAX_BYTES))
        output_limit = max(1, int(max_output_chars or _DEFAULT_READ_MAX_OUTPUT_CHARS))
        rendered: list[str] = []
        rendered_lines = 0
        source_bytes = 0
        scanned_bytes = 0
        rendered_chars = 0
        source_budget_hit = False
        scan_budget_hit = False
        output_budget_hit = False

        info = p.stat()
        if not stat.S_ISREG(info.st_mode):
            return ToolOutcome('Error: Read requires a regular file.', 'error', 'unsupported_file_type')
        file_size = info.st_size
        observed = None
        preview_hash = hashlib.sha256() if _capture_file_version else None
        preview_start = preview_length = 0
        flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        stream = os.fdopen(os.open(p, flags), 'rb') if _capture_file_version else p.open('rb')
        with stream as handle:
            if preview_hash is not None:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return ToolOutcome('Error: Read requires a regular file.', 'error', 'unsupported_file_type')
                stamp = file_state.FileStamp.from_stat(info)
                file_size = stamp.size
            if not force and file_size > 0:
                if _is_binary_bytes(handle.read(1024)):
                    return _actionable_binary_error(p)
                handle.seek(0)

            if start and (line_limit is None or line_limit > 0):
                scanned_bytes, scan_budget_hit = _skip_lines(handle, start, scan_limit)

            while not scan_budget_hit:
                if line_limit is not None and rendered_lines >= line_limit:
                    break
                if source_bytes >= byte_limit:
                    source_budget_hit = handle.tell() < file_size
                    break
                if scanned_bytes >= file_size:
                    break
                if scanned_bytes >= scan_limit:
                    scan_budget_hit = True
                    break

                prefix = f"{start + rendered_lines + 1:6}\t"
                output_room = output_limit - rendered_chars
                if output_room <= len(prefix):
                    output_budget_hit = True
                    break

                source_remaining = byte_limit - source_bytes
                raw_start = handle.tell() if preview_hash is not None else 0
                raw, ended, eof, consumed, capture_hit, scan_hit = _read_logical_line(
                    handle, max(1, source_remaining), scan_limit - scanned_bytes,
                )
                scanned_bytes += consumed
                if not raw and eof:
                    break

                if preview_hash is not None and raw:
                    if preview_length == 0:
                        preview_start = raw_start
                    preview_hash.update(raw)
                    preview_length += len(raw)
                text = raw.decode(
                    "utf-8-sig" if raw_start == 0 and _capture_file_version else "utf-8",
                    errors="ignore" if capture_hit or scan_hit else "replace",
                )
                formatted = prefix + text
                formatted_len = len(formatted)

                if rendered_chars + formatted_len > output_limit:
                    available = output_limit - rendered_chars
                    if available > len(prefix):
                        rendered.append(formatted[:available])
                        rendered_chars += available
                    output_budget_hit = True
                    break

                source_bytes += len(raw)
                rendered.append(formatted)
                rendered_chars += formatted_len
                rendered_lines += 1

                if capture_hit:
                    source_budget_hit = handle.tell() < file_size
                    break
                if scan_hit:
                    scan_budget_hit = scanned_bytes < file_size
                    break
                if not ended:
                    if not eof:
                        scan_budget_hit = True
                    break

            if preview_hash is not None:
                if file_state.FileStamp.from_stat(os.fstat(handle.fileno())) != stamp:
                    return ToolOutcome('File changed while being read. Re-read it before editing.',
                                       'error', 'file_version_conflict')
                if rendered or file_size == 0:
                    observed = file_state.ReadObservation(stamp, preview_start, preview_length, preview_hash.digest())

        def finish(text):
            if observed is None:
                return text
            return ToolOutcome(text, meta={'_file_observation': observed})

        if scan_budget_hit:
            marker = (
                f"[... Read stopped after scanning {scan_limit:,} bytes; "
                "use a smaller offset or a narrower file ...]\n"
            )
            return finish(_with_stop_marker(rendered, "\n" + marker if rendered else marker, output_limit))
        elif source_budget_hit:
            marker = (
                f"[... Read stopped after {byte_limit:,} source bytes; use "
                "offset and limit to request another line range ...]\n"
            )
            return finish(_with_stop_marker(rendered, "\n" + marker if rendered else marker, output_limit))
        elif output_budget_hit:
            marker = (
                f"[... Read output capped at {output_limit:,} characters to "
                "keep memory and model context bounded ...]\n"
            )
            return finish(_with_stop_marker(rendered, "\n" + marker if rendered else marker, output_limit))
        if not rendered:
            return finish("(empty file)")
        return finish("".join(rendered))
    except Exception as e:
        return ToolOutcome(f"Error: {e}", "error", "filesystem_error")


# ── Agricultural GIS & Remote Sensing (Lazy Imports) ──────────────────────

def inspect_geotiff(
    path: Path | str,
    max_pixels: int = 1_000_000,
    config: dict | None = None,
    raster: dict | None = None,
) -> str:
    """Inspect a raster using an explicit display recipe; only attach completed PNGs."""
    from jjkingcode.tools.raster import inspect_raster

    result = inspect_raster(path, options=raster, max_pixels=max_pixels)
    if result.error:
        return ToolOutcome(result.report, "error", result.error)
    if result.png is not None and config is not None:
        from jjkingcode.tools.registry import _pending_images_lock
        try:
            b64 = base64.b64encode(result.png).decode("ascii")
            ctx = runtime.get_ctx(config)
            with _pending_images_lock:
                ctx.pending_images.append(b64)
                ctx.pending_image = b64
        except Exception as exc:
            return ToolOutcome(
                f"{result.report}\nPreview attachment failed: {type(exc).__name__}: {exc}",
                "error", "raster_attachment_error",
            )
        return ToolOutcome(
            result.report + (
                "\n[Multimodal Vision Context: Raster preview attached with the recipe above. "
                "Do not infer physical meaning from display colors alone.]"
            ),
            meta={"_attached_images": [b64]},
        )
    return result.report


def inspect_shapefile(
    path: Path | str, limit: int = 10, *, vector: dict | None = None,
    config: dict | None = None, max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS,
) -> str:
    """Inspect GIS vector datasets (SHP, GeoPackage, GeoJSON)."""
    from jjkingcode.tools.vector import inspect_vector
    from jjkingcode.tools.security import make_path_checker

    checker = make_path_checker(config, read_only=True).check_path if config is not None else None
    result = inspect_vector(path, options=vector, limit=limit,
                            max_output_chars=max_output_chars, check_path=checker)
    if result.error:
        status = "denied" if result.error == "path_denied" else "error"
        return ToolOutcome(result.report, status, result.error)
    return result.report


def _inspect_geojson(path: Path, limit: int) -> str:
    return inspect_shapefile(path, limit=limit)


# ── Spreadsheet & Table Processing (O(scan_limit) bounded) ────────────────

def _format_table(
    rows: list[list],
    title: str,
    total_hint: str = "",
    max_col_width: int = 200,
    max_output_chars: int = 50_000,
) -> str:
    """Format rows as a readable text table with bounded character length."""
    if not rows:
        return "(empty)"

    n_cols = max(len(r) for r in rows)
    widths = [0] * n_cols
    for row in rows[:50]:
        for j, cell in enumerate(row):
            if j < n_cols:
                widths[j] = min(max(widths[j], len(str(cell))), max_col_width)

    lines = [f"{title} ({total_hint})\n"]
    chars_accumulated = len(lines[0])

    for i, row in enumerate(rows):
        cells = []
        for j in range(n_cols):
            val = row[j] if j < len(row) else ""
            cells.append(str(val)[:max_col_width].ljust(widths[j]))
        row_str = " | ".join(cells)
        if chars_accumulated + len(row_str) + 1 > max_output_chars:
            lines.append(
                f"\n[... Output truncated at row {i} ({chars_accumulated:,} chars) to protect context window. "
                "Use mode='summary' for column statistics, or specify a narrower slice ...]"
            )
            break
        lines.append(row_str)
        chars_accumulated += len(row_str) + 1
        if i == 0:
            sep = "-+-".join("-" * max(w, 1) for w in widths)
            lines.append(sep)
            chars_accumulated += len(sep) + 1

    return "\n".join(lines)


_MISSING_TABLE_TOKENS = frozenset({"nan", "null", "none", "na", "#n/a"})
_DATE_COL_KEYWORDS = ("date", "time", "day", "year", "month")
_FLOAT_START_CHARS = frozenset("0123456789+-.iI")


def _compute_table_stats(rows: list[list], title: str, total_rows: int | None = None, *, has_more: bool = False) -> str:
    """Compute column-level summary statistics for tabular data."""
    if not rows:
        return f"{title}: (empty table)"

    headers = [str(c).strip() or f"col_{j+1}" for j, c in enumerate(rows[0])]
    data_rows = rows[1:]
    n_data_rows = len(data_rows)
    actual_total = total_rows if total_rows is not None else n_data_rows

    calc_hint = (
        f"statistics calculated over all {n_data_rows:,} rows"
        if actual_total <= n_data_rows
        else f"statistics calculated over first {n_data_rows:,} of {actual_total:,} rows"
    )
    if has_more:
        calc_hint = f"statistics calculated over first {n_data_rows:,} rows only"
    count_label = f"{actual_total:,}" + ("+" if has_more else "")
    lines = [
        f"Spreadsheet Summary: {title}",
        f"Total rows: {count_label} | Columns: {len(headers)} ({calc_hint})\n",
        "Column Statistics:",
    ]

    for j, col_name in enumerate(headers):
        col_lower = col_name.lower()
        is_date_hint = any(k in col_lower for k in _DATE_COL_KEYWORDS)

        if is_date_hint:
            non_empty_count = 0
            first_v = ""
            last_v = ""
            for r in data_rows:
                if j >= len(r):
                    continue
                v = r[j]
                if v is None:
                    continue
                sv = v if isinstance(v, str) else str(v)
                stripped = sv.strip()
                if not stripped:
                    continue
                if len(stripped) <= 4 and stripped.lower() in _MISSING_TABLE_TOKENS:
                    continue
                if non_empty_count == 0:
                    first_v = stripped
                last_v = stripped
                non_empty_count += 1
            if non_empty_count > 0:
                lines.append(
                    f"- `{col_name}` (temporal/date): span: {first_v} -> {last_v}, "
                    f"non-null: {non_empty_count:,}, missing: {n_data_rows - non_empty_count:,}"
                )
                continue
            lines.append(
                f"- `{col_name}` (text/cat): 0 unique, "
                f"samples: [], non-null: 0, missing: {n_data_rows:,}"
            )
            continue

        non_empty = []
        for r in data_rows:
            if j >= len(r):
                continue
            v = r[j]
            if v is None:
                continue
            sv = v if isinstance(v, str) else str(v)
            stripped = sv.strip()
            if not stripped:
                continue
            if len(stripped) <= 4 and stripped.lower() in _MISSING_TABLE_TOKENS:
                continue
            non_empty.append(v)

        n_non_empty = len(non_empty)
        missing_count = n_data_rows - n_non_empty

        if n_non_empty > 0:
            threshold = n_non_empty * 0.7
            num_count = 0
            failures = 0
            vmin = float("inf")
            vmax = float("-inf")
            vsum = 0.0
            possible = True
            for v in non_empty:
                if type(v) is int or type(v) is float:
                    fv = float(v)
                else:
                    sv = v if isinstance(v, str) else str(v)
                    lead = sv.lstrip()
                    ch = lead[0]
                    if ch not in _FLOAT_START_CHARS and ord(ch) <= 127:
                        failures += 1
                        if n_non_empty - failures < threshold:
                            possible = False
                            break
                        continue
                    try:
                        fv = float(sv)
                    except ValueError:
                        failures += 1
                        if n_non_empty - failures < threshold:
                            possible = False
                            break
                        continue
                num_count += 1
                if fv < vmin:
                    vmin = fv
                if fv > vmax:
                    vmax = fv
                vsum += fv

            if possible and num_count >= threshold and num_count > 0:
                vmean = vsum / num_count
                lines.append(
                    f"- `{col_name}` (numeric): min: {vmin:.4g}, max: {vmax:.4g}, "
                    f"mean: {vmean:.4g}, non-null: {n_non_empty:,}, missing: {missing_count:,}"
                )
                continue

        unique = dict.fromkeys(non_empty)
        unique_count = len(unique)
        sample_str = ", ".join(f"'{s}'" for s in islice(unique, 3))
        lines.append(
            f"- `{col_name}` (text/cat): {unique_count:,} unique, "
            f"samples: [{sample_str}], non-null: {n_non_empty:,}, missing: {missing_count:,}"
        )

    return "\n".join(lines)


def _table_scan_limit(mode: str, max_rows: int) -> int:
    return 1 + (20_000 if mode in ("summary", "stats", "both", "auto") else max_rows)


def _render_spreadsheet(
    rows: list[list], title: str, has_more: bool, mode: str,
    max_rows: int, max_col_width: int, max_output_chars: int,
) -> str:
    total = len(rows) - 1
    preview = mode == "auto" and (total > 300 or has_more)
    summary = ""
    if preview or mode in ("summary", "stats", "both"):
        summary = _compute_table_stats(rows, title, has_more=has_more)

    def capped(text: str) -> str:
        if len(text) <= max_output_chars:
            return text
        return _with_stop_marker([text], "\n[... Output truncated to protect context window ...]", max_output_chars)

    if mode in ("summary", "stats") or len(summary) >= max_output_chars:
        return capped(summary)
    count = f"{total}+" if has_more else str(total)
    shown = min(total, 25 if preview else max_rows)
    if preview:
        title += " Preview"
        hint = f"first {shown} of {count} rows; use mode='data' with max_rows for more rows"
    elif has_more or total > shown:
        hint = f"showing {shown} of {count} rows"
    else:
        hint = f"showing {shown} rows"
    prefix = summary + "\n\n" if summary else ""
    table = _format_table(rows[:shown + 1], title, total_hint=hint, max_col_width=max_col_width,
                          max_output_chars=max_output_chars - len(prefix))
    return capped(prefix + table)


def _read_csv_file(
    path: Path,
    max_rows: int,
    delimiter: str = ",",
    mode: str = "auto",
    max_col_width: int = 200,
    max_output_chars: int = 50_000,
) -> str:
    """Read a CSV/TSV file with O(scan_limit) bounded scanning."""
    rows = []
    has_more = False
    scan_limit = _table_scan_limit(mode, max_rows)
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.reader(f, delimiter=delimiter)
        for i, row in enumerate(reader):
            if i >= scan_limit:
                has_more = True
                break
            rows.append(row)

    if not rows:
        return f"Empty file: {path.name}"
    return _render_spreadsheet(rows, path.name, has_more, mode, max_rows, max_col_width, max_output_chars)


def _read_xlsx_file(
    path: Path,
    sheet: str | None,
    max_rows: int,
    mode: str = "auto",
    max_col_width: int = 200,
    max_output_chars: int = 50_000,
) -> str:
    """Read an Excel file with O(scan_limit) bounded scanning."""
    try:
        import openpyxl
    except ImportError:
        return (
            "Excel reading requires openpyxl. Install with:\n"
            "  pip install openpyxl"
        )

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheet_names = wb.sheetnames

        if sheet and sheet in sheet_names:
            ws = wb[sheet]
        elif sheet and sheet.isdigit():
            idx = int(sheet) - 1
            if 0 <= idx < len(sheet_names):
                ws = wb[sheet_names[idx]]
            else:
                return f"Sheet index {sheet} out of range. Available: {', '.join(sheet_names)}"
        elif sheet:
            return f"Sheet '{sheet}' not found. Available: {', '.join(sheet_names)}"
        else:
            ws = wb.active

        rows = []
        has_more = False
        scan_limit = _table_scan_limit(mode, max_rows)
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= scan_limit:
                has_more = True
                break
            rows.append([str(c) if c is not None else "" for c in row])
    finally:
        wb.close()

    if not rows:
        return f"Empty sheet: {ws.title}"
    header = f"Excel: {path.name}, sheet: {ws.title}"
    if len(sheet_names) > 1:
        header += f" (sheets: {', '.join(sheet_names)})"

    return _render_spreadsheet(rows, header, has_more, mode, max_rows, max_col_width, max_output_chars)


def _read_xls_file(
    path: Path,
    sheet: str | None,
    max_rows: int,
    mode: str = "auto",
    max_col_width: int = 200,
    max_output_chars: int = 50_000,
) -> str:
    """Read a legacy .xls file via xlrd with bounded row scanning."""
    import xlrd

    wb = xlrd.open_workbook(str(path), on_demand=True)
    try:
        sheet_names = wb.sheet_names()
        if sheet and sheet in sheet_names:
            ws = wb.sheet_by_name(sheet)
        elif sheet and sheet.isdigit():
            idx = int(sheet) - 1
            if 0 <= idx < len(sheet_names):
                ws = wb.sheet_by_index(idx)
            else:
                return f"Sheet index {sheet} out of range. Available: {', '.join(sheet_names)}"
        elif sheet:
            return f"Sheet '{sheet}' not found. Available: {', '.join(sheet_names)}"
        else:
            ws = wb.sheet_by_index(0)

        scan_limit = _table_scan_limit(mode, max_rows)
        has_more = ws.nrows > scan_limit
        rows = []
        for r_idx in range(min(ws.nrows, scan_limit)):
            row_vals = []
            for cell in ws.row(r_idx):
                if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row_vals.append("")
                elif cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        row_vals.append(xlrd.xldate_as_datetime(cell.value, wb.datemode).isoformat())
                    except Exception:
                        row_vals.append(str(cell.value))
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    row_vals.append(str(bool(cell.value)))
                elif cell.ctype == xlrd.XL_CELL_ERROR:
                    row_vals.append(xlrd.error_text_from_code.get(cell.value, "#ERR"))
                elif cell.ctype == xlrd.XL_CELL_NUMBER and isinstance(cell.value, float) and cell.value.is_integer():
                    row_vals.append(str(int(cell.value)))
                else:
                    row_vals.append(str(cell.value))
            rows.append(row_vals)
        ws_name = ws.name
    finally:
        wb.release_resources()

    if not rows:
        return f"Empty sheet: {ws_name}"
    header = f"Excel (.xls): {path.name}, sheet: {ws_name}"
    if len(sheet_names) > 1:
        header += f" (sheets: {', '.join(sheet_names)})"

    return _render_spreadsheet(rows, header, has_more, mode, max_rows, max_col_width, max_output_chars)


def _read_excel(params: dict, config: dict) -> str:
    """Read data from an Excel (.xlsx/.xls) or CSV/TSV file."""
    file_path = params.get("file_path", "")
    if not file_path:
        return "Error: missing required parameter 'file_path'"
    p = Path(file_path)
    if not p.exists():
        return f"Error: file not found: {file_path}"

    ext = p.suffix.lower()
    sheet = str(params["sheet"]) if params.get("sheet") is not None else None
    raw_max_rows = params.get("max_rows") if params.get("max_rows") is not None else params.get("limit")
    mode = params.get("mode", "auto")
    try:
        max_rows = max(1, min(int(raw_max_rows), 10000)) if raw_max_rows is not None else 100
        max_col_width = max(1, int(params.get("max_col_width", 200)))
        max_output_chars = max(1, int((config or {}).get("tool_read_max_output_chars", _DEFAULT_READ_MAX_OUTPUT_CHARS)))
        if ext in (".csv", ".tsv"):
            delimiter = "\t" if ext == ".tsv" else ","
            return _read_csv_file(
                p,
                max_rows=max_rows,
                delimiter=delimiter,
                mode=mode,
                max_col_width=max_col_width,
                max_output_chars=max_output_chars,
            )
        elif ext == ".xls":
            import importlib.util
            if importlib.util.find_spec("xlrd") is None:
                return (
                    "Error: legacy .xls files require xlrd (not installed in this environment). "
                    "Install xlrd or convert the workbook to .xlsx."
                )
            return _read_xls_file(
                p,
                sheet=sheet,
                max_rows=max_rows,
                mode=mode,
                max_col_width=max_col_width,
                max_output_chars=max_output_chars,
            )
        elif ext == ".xlsx":
            return _read_xlsx_file(
                p,
                sheet=sheet,
                max_rows=max_rows,
                mode=mode,
                max_col_width=max_col_width,
                max_output_chars=max_output_chars,
            )
        else:
            return f"Error: unsupported file format '{ext}' (expected .xlsx, .xls, .csv, .tsv)"
    except Exception as e:
        return f"Error reading {ext} file: {type(e).__name__}: {e}"


# ── Multimodal Images & OCR (Lazy Imports & Clean Fallback) ────────────────

def vision_readiness(config: dict | None = None) -> dict:
    import importlib.util
    from jjkingcode.core.image_capabilities import image_input_support, is_explicit_image_model
    from jjkingcode.core.providers import detect_provider, get_api_key, provider_endpoint

    config = config or {}
    model = config.get("image_vision_model")
    configured = is_explicit_image_model(model)
    supported = image_input_support({**config, "model": model}) if configured else None
    pillow = importlib.util.find_spec("PIL") is not None
    ocr = pillow and importlib.util.find_spec("pytesseract") is not None

    cred_ready = False
    if configured:
        prov = detect_provider(model)
        if prov in {"ollama", "lmstudio"}:
            cred_ready = True
        elif prov == "custom":
            cred_ready = bool(str(config.get("custom_base_url") or "").strip())
        else:
            cred_ready = bool(get_api_key(prov, config))

    target = f"{model} @ {provider_endpoint(detect_provider(model), config).rstrip('/')}" if (supported is True and cred_ready) else None
    return {"configured": configured, "sdk": pillow, "available": supported is True and pillow and cred_ready,
            "fallback_model": model if configured else None, "target": target, "ocr_available": ocr,
            "native": image_input_support(config, with_tools=not config.get("no_tools")),
            "connection": "unverified"}


def _normalize_to_pil(data: bytes, *, allowed_formats: set[str] | None = None):
    from PIL import Image
    from jjkingcode.common.media import MediaError
    max_image_bytes = 32 * 1024 * 1024
    if not data or len(data) > max_image_bytes:
        raise MediaError("图片为空或超过32MB", code="image_too_large", status=413)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if (allowed_formats and image.format not in allowed_formats) or image.width * image.height > 20_000_000:
                    raise MediaError("图片格式不支持或超过2000万像素", code="invalid_image")
                image.load()
                normalized = image.convert("RGB")
                normalized.info.clear()
                normalized.thumbnail((4096, 4096))
                return normalized
    except MediaError:
        raise
    except Exception as exc:
        raise MediaError("图片损坏、格式不符或像素超限", code="invalid_image") from exc


def normalize_image(data: bytes, *, allowed_formats: set[str] | None = None) -> bytes:
    from jjkingcode.common.media import MediaError
    max_image_bytes = 32 * 1024 * 1024
    normalized = _normalize_to_pil(data, allowed_formats=allowed_formats)
    try:
        output = io.BytesIO()
        normalized.save(output, format="PNG")
        result = output.getvalue()
        if len(result) > max_image_bytes:
            raise MediaError("转换后的图片超过32MB，请缩小图片", code="image_too_large", status=413)
        return result
    except MediaError:
        raise
    except Exception as exc:
        raise MediaError("图片损坏、格式不符或像素超限", code="invalid_image") from exc
    finally:
        normalized.close()


def understand_image(data: bytes, config: dict) -> dict:
    from jjkingcode.common.media import MediaError
    from jjkingcode.core import providers, quota

    model = config.get("image_vision_model")
    if not vision_readiness(config)["available"]:
        raise MediaError("备用识图模型未配置或图片输入能力未确认", code="vision_not_ready", status=409)
    png = normalize_image(data, allowed_formats={"PNG", "JPEG", "WEBP", "GIF", "BMP"})
    instruction = ("提取图片可直接看见的文字、数字、单位和画面信息。模糊处标记不清楚；"
                   "不推断日期、地点、品种或确定诊断。只返回待人工校对的描述。")
    messages = [{"role": "user", "content": instruction, "images": [base64.b64encode(png).decode("ascii")]}]
    scoped = {**config, "model": model, "no_tools": True, "max_tokens": min(config.get("max_tokens") or 2048, 2048)}
    final = None
    try:
        for event in providers.stream(model=model, system="描述原图，避免推测。", messages=messages,
                                      tool_schemas=[], config=scoped):
            if isinstance(event, providers.AssistantTurn):
                final = event
    except quota.QuotaExceeded as exc:
        raise MediaError(exc.reason, code="budget_exceeded", status=409) from None
    except Exception as exc:
        raise MediaError("备用识图失败，原图已保留，不会自动切换或重试", code="cloud_unavailable", status=503) from exc
    if final is None or final.tool_calls or not final.text.strip() or len(final.text) > 32 * 1024:
        raise MediaError("备用模型没有返回有效图片描述", code="invalid_cloud_output", status=502)
    text = final.text.strip()
    return {"text": text, "segments": [{"raw": text}], "processor": "cloud_vision", "model": model,
            "complete": False, "status": "vision_unreviewed"}


def ocr_image_bytes(image_bytes: bytes, lang: str = "eng") -> str:
    """Best-effort local OCR, never a cloud fallback or visual description."""
    try:
        import pytesseract

        image = _normalize_to_pil(image_bytes)
        try:
            return pytesseract.image_to_string(image, lang=lang, timeout=15).strip()
        finally:
            image.close()
    except Exception:
        return ""


_DEFAULT_OCR_IMAGE_BYTES = ocr_image_bytes


def _read_image(params: dict, config: dict) -> str:
    """Extract text from an image; route raster containers through semantic inspection."""
    file_path = params.get("file_path", "")
    if not file_path:
        return "Error: missing required parameter 'file_path'"
    p = Path(file_path)
    if not p.exists():
        return f"Error: file not found: {file_path}"
    if p.suffix.lower() in _RASTER_EXTS or (p.suffix.lower() == ".asc" and _is_aaigrid_file(p)):
        return inspect_geotiff(p, config=config, raster=params.get("raster"))

    from jjkingcode.common.media import MediaError
    from jjkingcode.core.image_capabilities import image_input_support

    mode = params.get("mode", "both")
    native_vision = mode != "ocr" and image_input_support(config, with_tools=True) is True
    try:
        with p.open("rb") as source:
            raw_bytes = source.read(32 * 1024 * 1024 + 1)
        if native_vision:
            png = normalize_image(raw_bytes)
            return ToolOutcome(f"已载入 {p.name}，图片将在本轮交给当前模型。",
                               meta={"_native_image": base64.b64encode(png).decode("ascii")})
        normalized_img = _normalize_to_pil(raw_bytes)
    except MediaError as exc:
        return ToolOutcome(exc.message, "error", exc.code)
    except (ImportError, OSError):
        return ToolOutcome("无法打开图片或未安装本地解码依赖。", "error", "image_not_ready")

    try:
        if mode == "visual":
            return ToolOutcome("当前模型的图像与工具联合输入能力未确认。请切换模型；不会改用其他云服务。",
                               "error", "image_input_unavailable")
        lang = params.get("language") or "chi_sim+eng"
        if ocr_image_bytes is _DEFAULT_OCR_IMAGE_BYTES:
            try:
                import pytesseract
                text = pytesseract.image_to_string(normalized_img, lang=lang, timeout=15).strip()
            except Exception:
                text = ""
        else:
            text = ocr_image_bytes(raw_bytes, lang)
    finally:
        normalized_img.close()
    if not text:
        return ToolOutcome("本地 OCR 未取得文字（也可能缺少 OCR 或语言包）。原图未发送到其他服务。",
                           "error", "ocr_not_ready")
    return ToolOutcome(f"本地 OCR（仅文字，不含画面理解；请校对）— {p.name}:\n\n{text}")



# ── PDF Processing (Lazy Imports) ─────────────────────────────────────────

def _extract_page_prefix(page, fitz_module=None, char_cap: int = 50_000) -> tuple[str, bool]:
    """Extract page text in natural reading order with character budget guard."""
    if char_cap <= 0:
        return "", True

    try:
        text = page.get_text("text") or ""
    except Exception:
        return "", False

    if len(text) > char_cap:
        return text[:char_cap], True
    return text, False


def _parse_page_range_capped(
    spec: str,
    total: int,
    max_pages: int | None = None,
) -> tuple[list[int], bool]:
    pages = []
    seen = set()

    def _add(page: int) -> bool:
        if not 0 <= page < total:
            return False
        if page in seen:
            return False
        if max_pages is not None and len(pages) >= max_pages:
            return True
        seen.add(page)
        pages.append(page)
        return False

    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            start = max(int(a) - 1, 0)
            end = min(int(b), total)
            for page in range(start, end):
                if _add(page):
                    return sorted(pages), True
        elif part.isdigit():
            if _add(int(part) - 1):
                return sorted(pages), True
    return sorted(pages), False


def _read_pdf(params: dict, config: dict) -> str:
    """Read text content from a PDF file."""
    try:
        import pymupdf as fitz
    except ImportError:
        return (
            "PDF reading requires pymupdf. Install with:\n"
            "  pip install pymupdf"
        )

    file_path = params["file_path"]
    pages = params.get("pages")
    p = Path(file_path)

    if not p.exists():
        return f"Error: file not found: {file_path}"
    if not p.suffix.lower() == ".pdf":
        return f"Error: not a PDF file: {file_path}"

    try:
        try:
            char_cap = int(config.get("pdf_extract_max_chars", 50_000))
        except (TypeError, ValueError):
            char_cap = 50_000
        try:
            page_cap = int(config.get("pdf_extract_max_pages", 50))
        except (TypeError, ValueError):
            page_cap = 50
        try:
            file_byte_cap = int(config.get(
                "pdf_extract_max_file_bytes", _DEFAULT_PDF_MAX_FILE_BYTES,
            ))
        except (TypeError, ValueError):
            file_byte_cap = _DEFAULT_PDF_MAX_FILE_BYTES
        char_cap = max(1_000, char_cap)
        page_cap = max(1, page_cap)
        file_byte_cap = max(1_024, file_byte_cap)
        if p.stat().st_size > file_byte_cap:
            return (
                f"Error: PDF is larger than the {file_byte_cap:,}-byte extraction "
                "limit; use a narrower source file or raise pdf_extract_max_file_bytes."
            )

        doc = fitz.open(str(p))
        toc = []
        try:
            total = len(doc)
            if not pages or total > 5:
                try:
                    toc = doc.get_toc(simple=True) or []
                except Exception:
                    toc = []
            if pages:
                page_list, page_range_truncated = _parse_page_range_capped(
                    pages, total, max_pages=page_cap,
                )
            else:
                page_list = list(range(min(total, page_cap)))
                page_range_truncated = total > page_cap

            text_parts = []
            extracted_chars = 0
            source_truncated = page_range_truncated
            for i in page_list:
                if extracted_chars >= char_cap:
                    source_truncated = True
                    break
                if not (0 <= i < total):
                    continue
                page = doc[i]
                remaining = char_cap - extracted_chars
                text, page_truncated = _extract_page_prefix(page, fitz, remaining)
                source_truncated = source_truncated or page_truncated
                clean_text = text.strip()
                if not clean_text:
                    continue
                if len(clean_text) > remaining:
                    clean_text = clean_text[:remaining]
                    source_truncated = True
                text_parts.append(f"--- Page {i+1} ---\n{clean_text}")
                extracted_chars += len(clean_text)
                if extracted_chars >= char_cap or page_truncated:
                    source_truncated = True
                    break
        finally:
            doc.close()

        toc_block = ""
        if toc:
            toc_lines = ["Table of Contents:"]
            for level, title, page_num in toc[:40]:
                indent = "  " * max(0, int(level) - 1)
                clean_title = " ".join(str(title).split())
                toc_lines.append(f"{indent}- {clean_title} (p. {page_num})")
            if len(toc) > 40:
                toc_lines.append(f"... ({len(toc) - 40} more TOC entries)")
            toc_block = "\n".join(toc_lines) + "\n\n"

        if not text_parts:
            message = (
                f"PDF has {total} pages but no extractable text (may be scanned/image-only). "
                "Use the workbench PDF page viewer or render pages / OCR to inspect visually."
            )
            if source_truncated:
                message += (
                    f" Extraction also stopped at {char_cap:,} characters or "
                    f"{page_cap} pages; use a narrower `pages` range."
                )
            return f"{toc_block}{message}" if toc_block else message

        header = f"PDF: {p.name} ({total} pages, showing {len(text_parts)})\n\n{toc_block}"
        content = "\n\n".join(text_parts)
        full_text = header + content

        redirect = None if config.get("_skip_summary_redirect") else _maybe_redirect_to_summarize(
            full_text, str(p), config,
        )
        if redirect:
            return redirect

        if source_truncated:
            content += (
                f"\n\n[... ReadPDF stopped at {char_cap:,} extracted characters "
                f"or {page_cap} pages; use a narrower `pages` range or "
                "SummarizeLargeFile for complete coverage ...]"
            )

        return header + content

    except Exception as e:
        return f"Error reading PDF: {type(e).__name__}: {e}"


def _read_office_doc(params: dict, config: dict) -> str:
    """Read structured text content from a .docx or .pptx file."""
    from jjkingcode.tools.documents import extract_docx_pages, extract_pptx_slides

    file_path = params["file_path"]
    pages_spec = params.get("pages")
    p = Path(file_path)
    if not p.exists():
        return f"Error: file not found: {file_path}"
    ext = p.suffix.lower()
    if ext not in (".docx", ".pptx"):
        return f"Error: unsupported office document format: {ext}"

    try:
        char_cap = max(1_000, int(config.get("pdf_extract_max_chars", 50_000)))
    except (TypeError, ValueError):
        char_cap = 50_000
    try:
        byte_cap = max(1_024, int(config.get("pdf_extract_max_file_bytes", _DEFAULT_PDF_MAX_FILE_BYTES)))
    except (TypeError, ValueError):
        byte_cap = _DEFAULT_PDF_MAX_FILE_BYTES

    try:
        if p.stat().st_size > byte_cap:
            return f"Error: {ext} file exceeds the {byte_cap:,}-byte extraction limit."
        raw = p.read_bytes()
        if ext == ".docx":
            units = extract_docx_pages(raw)
            unit_label = "sections"
            item_prefix = "Section"
        else:
            slides = extract_pptx_slides(raw)
            units = [s["text"] for s in slides]
            unit_label = "slides"
            item_prefix = "Slide"

        total = len(units)
        if not units:
            return f"{ext.lstrip('.').upper()}: {p.name} (empty document)"

        if pages_spec:
            selected, truncated = _parse_page_range_capped(pages_spec, total, max_pages=200)
        else:
            selected = list(range(total))
            truncated = False

        parts: list[str] = []
        used = 0
        for idx in selected:
            if not (0 <= idx < total):
                continue
            chunk = units[idx].strip()
            if not chunk:
                continue
            remaining = char_cap - used
            if remaining <= 0:
                truncated = True
                break
            if len(chunk) > remaining:
                chunk = chunk[:remaining]
                truncated = True
            header_line = "" if ext == ".pptx" else f"--- {item_prefix} {idx + 1} ---\n"
            parts.append(f"{header_line}{chunk}")
            used += len(chunk)
            if used >= char_cap:
                truncated = True
                break

        header = f"{ext.lstrip('.').upper()}: {p.name} ({total} {unit_label}, showing {len(parts)})\n\n"
        content = "\n\n".join(parts) if parts else "(empty document)"
        full_text = header + content
        redirect = None if config.get("_skip_summary_redirect") else _maybe_redirect_to_summarize(
            full_text, str(p), config,
        )
        if redirect:
            return redirect
        if truncated:
            content += (
                f"\n\n[... Output stopped at {char_cap:,} chars or page limit; "
                "use a narrower `pages` range or SummarizeLargeFile for complete coverage ...]"
            )
        return header + content
    except Exception as e:
        return f"Error reading {ext} file: {type(e).__name__}: {e}"


# ── Large File Summarization (Map-Reduce) ──────────────────────────────────

def _estimate_text_tokens(text: str) -> int:
    return len(text) if _is_cjk_heavy(text) else int(len(text) * _TOKENS_PER_CHAR)


def _is_cjk_heavy(text: str, sample_chars: int = 2000) -> bool:
    if not text:
        return False
    sample = text[:sample_chars]
    cjk = sum(
        1 for ch in sample
        if "一" <= ch <= "鿿"
        or "㐀" <= ch <= "䶿"
        or "぀" <= ch <= "ゟ"
        or "゠" <= ch <= "ヿ"
        or "가" <= ch <= "힯"
    )
    return cjk / max(len(sample), 1) > 0.20


def _maybe_redirect_to_summarize(text: str, file_path: str, config: dict) -> str | None:
    """Redirect to Read with mode='summary' or SummarizeLargeFile if text would risk context overflow."""
    if not text:
        return None
    from jjkingcode.core.compaction import get_context_limit

    model = config.get("model", "")
    declared_ctx = get_context_limit(model, config) or 32768
    safe_ctx = min(declared_ctx, 30000)

    estimated_tokens = _estimate_text_tokens(text)

    safe_tool_result_tokens = int((safe_ctx - 6000) * 0.7)
    if estimated_tokens <= safe_tool_result_tokens:
        return None

    p = Path(file_path)
    ext = p.suffix.lower()
    _DATA_EXTS = {".csv", ".tsv", ".json", ".geojson", ".xml", ".yaml", ".yml", ".sql"}
    if ext in _DATA_EXTS:
        return (
            f"[ReadTooLarge: Structured data file `{p.name}` is too large to return directly as raw text "
            f"(estimated {estimated_tokens:,} tokens vs context limit {declared_ctx:,}). "
            f"DO NOT summarize via document/paper Map-Reduce.\n\n"
            f"USE INSTEAD: Call `Read(file_path='{file_path}', mode='summary')` to inspect "
            f"column statistics and data types, or specify `max_rows` for a sliced preview, or run a dedicated Python "
            f"analysis script via `Bash` (using pandas/json) to process the dataset.]"
        )

    if ext in _PURE_BINARY_EXTS:
        return (
            f"Error: '{ext}' is a binary or geospatial file. Do not use Read or SummarizeLargeFile; "
            f"use dedicated GIS/crop model tools or Read(file_path=..., mode='summary') instead."
        )

    active_names = config.get("_active_tool_names")
    summary_enabled = ("SummarizeLargeFile" in active_names) if active_names is not None else True

    preview_chars = min(1500, len(text) // 8)
    preview = text[:preview_chars].rstrip()
    if not summary_enabled:
        return (
            f"[ReadTooLarge: file `{file_path}` is too large to return "
            f"directly — estimated {estimated_tokens:,} tokens vs model "
            f"context {declared_ctx:,} (safe tool-result ceiling "
            f"{safe_tool_result_tokens:,}).\n\n"
            "USE INSTEAD: Call `Read` again with a narrower `offset` and "
            "`limit`. A document-summary tool is not enabled for this tool "
            "profile.\n\n"
            f"PREVIEW (first {preview_chars} chars, for context only):\n\n"
            f"```\n{preview}\n```]"
        )
    return (
        f"[ReadTooLarge: file `{file_path}` is too large to return "
        f"directly — estimated {estimated_tokens:,} tokens vs model "
        f"context {declared_ctx:,} (safe tool-result ceiling "
        f"{safe_tool_result_tokens:,}).\n\n"
        f"USE INSTEAD: Call **SummarizeLargeFile** with "
        f"`file_path='{file_path}'` (and optional `focus=...`). It will "
        f"chunk the file, summarize each chunk via parallel sub-LLM "
        f"calls, then merge into a single summary that fits in your "
        f"context — no further action needed.\n\n"
        f"PREVIEW (first {preview_chars} chars, for context only — do "
        f"NOT use this as the file's content):\n\n```\n{preview}\n```]"
    )


def _read_file_for_summary(file_path: str, config: dict) -> str:
    p = Path(file_path)
    if not p.exists():
        return f"Error: file not found: {file_path}"
    if p.is_dir():
        return f"Error: {file_path} is a directory, not a file"
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        internal = {**config, "_skip_summary_redirect": True}
        content = _read_pdf({"file_path": str(p)}, internal)
        marker_index = content.find("\n\n[... ReadPDF stopped")
        if marker_index != -1:
            content = content[:marker_index]
        return content
    if suffix in (".docx", ".pptx"):
        internal = {**config, "_skip_summary_redirect": True}
        content = _read_office_doc({"file_path": str(p)}, internal)
        marker_index = content.find("\n\n[... Output stopped")
        if marker_index != -1:
            content = content[:marker_index]
        return content

    try:
        try:
            byte_cap = int(config.get(
                "summarize_max_input_bytes", _DEFAULT_SUMMARIZE_MAX_INPUT_BYTES,
            ))
        except (TypeError, ValueError):
            byte_cap = _DEFAULT_SUMMARIZE_MAX_INPUT_BYTES
        byte_cap = max(1_024, byte_cap)
        if p.stat().st_size > byte_cap:
            return (
                f"Error: file exceeds the {byte_cap:,}-byte summary input limit; "
                "use a smaller file or raise summarize_max_input_bytes."
            )
        with p.open("rb") as handle:
            raw = handle.read(byte_cap)
        return raw.decode("utf-8", errors="replace")
    except Exception as e:
        return f"Error reading {file_path}: {type(e).__name__}: {e}"


def _summarize_chunk_via_llm(
    text: str,
    focus: str,
    config: dict,
    mode: str = "single",
    chunk_idx: int = 0,
    total_chunks: int = 0,
) -> str:
    from jjkingcode.common.auxiliary import stream_auxiliary

    focus_clause = f" Focus on: {focus}." if focus else ""

    if mode == "single":
        sys_msg = (
            "You are summarizing a document for a user. Be concrete, "
            "specific, comprehensive. Preserve all named entities, numbers, "
            "and citations."
        )
        user_msg = (
            f"Summarize this document.{focus_clause}\n\n"
            f"Cover: main objectives/topics, methodology/structure, significant numbers/data, "
            f"key findings, and important conclusions. Use Markdown headings.\n\n"
            f"{text}"
        )
    elif mode == "map":
        sys_msg = (
            f"You are summarizing chunk {chunk_idx} of {total_chunks} of a "
            f"long document. Each chunk is a contiguous slice; you may not "
            f"see the whole document. Capture EVERY concrete fact, claim, "
            f"number, named entity, and method described in your chunk. A "
            f"later 'reduce' step will merge your summary with the others, "
            f"so prioritize specifics over polish."
        )
        user_msg = (
            f"Summarize chunk {chunk_idx}/{total_chunks}.{focus_clause}\n\n"
            f"Be exhaustive on specifics — names, numbers, results, citations, "
            f"section headings if present. Output as Markdown bullets.\n\n"
            f"{text}"
        )
    else:
        sys_msg = (
            "You are merging summaries of consecutive chunks of a single "
            "document into ONE unified summary. The chunks were processed "
            "independently; reconcile any tension; deduplicate; preserve "
            "all specifics (numbers, names, citations)."
        )
        user_msg = (
            f"Below are summaries of consecutive sections of a single "
            f"document.{focus_clause}\n\nMerge them into ONE coherent "
            f"summary covering: main objectives/topics, methodology/structure, "
            f"significant numbers/data, key findings, and important conclusions. Use "
            f"Markdown headings.\n\n{text}"
        )

    try:
        output_cap = int(config.get(
            "summarize_chunk_max_output_chars", _DEFAULT_SUMMARIZE_CHUNK_OUTPUT_CHARS,
        ))
    except (TypeError, ValueError):
        output_cap = _DEFAULT_SUMMARIZE_CHUNK_OUTPUT_CHARS
    output_cap = max(500, output_cap)
    internal = {**config, "no_tools": True}
    try:
        out = stream_auxiliary(
            sys_msg,
            [{"role": "user", "content": user_msg}],
            internal,
            require_complete=False,
            max_chars=output_cap,
            raise_on_error=True,
        )
    except Exception as e:
        from jjkingcode.core.quota import QuotaExceeded
        if isinstance(e, (QuotaExceeded, InterruptedError)):
            raise
        return f"[chunk-summarize error: {type(e).__name__}]"
    return out.strip() or "[chunk-summarize: empty response]"


def _is_failed_chunk(summary_text: str | None) -> bool:
    return summary_text is None or summary_text.startswith("[chunk-summarize")


def _plan_chunks(content: str, model_ctx: int) -> list[str]:
    n_tokens = _estimate_text_tokens(content)
    chunk_token_budget = max(_SUMMARIZE_MIN_CHUNK_TOKENS, model_ctx - _SUMMARIZE_RESERVED_TOKENS)
    if n_tokens <= chunk_token_budget:
        return [content]
    n_chunks = (n_tokens // chunk_token_budget) + 1
    overlap_chars = 200
    base_size = (len(content) + (n_chunks - 1) * overlap_chars) // n_chunks
    chunks: list[str] = []
    pos = 0
    while pos < len(content):
        end = min(pos + base_size + overlap_chars, len(content))
        chunks.append(content[pos:end])
        if end >= len(content):
            break
        pos = end - overlap_chars
    return chunks


def _summarize_large_file(params: dict, config: dict) -> str:
    from concurrent.futures import ThreadPoolExecutor
    from jjkingcode.core.compaction import get_context_limit

    file_path = params.get("file_path", "")
    if not file_path:
        return "Error: missing required parameter 'file_path'"
    focus = params.get("focus", "") or ""

    content = _read_file_for_summary(file_path, config)
    if content.startswith("Error"):
        return content

    model = config.get("model", "")
    model_ctx = get_context_limit(model, config) or 32768
    chunks = _plan_chunks(content, model_ctx)
    n_chunks = len(chunks)

    p = Path(file_path)
    n_chars = len(content)
    n_tokens_est = _estimate_text_tokens(content)

    if n_chunks == 1:
        summary = _summarize_chunk_via_llm(chunks[0], focus, config, mode="single")
        if _is_failed_chunk(summary):
            return f"Error: summarizing `{p.name}` failed — {summary} (model/provider issue). Retry, or summarize a narrower range."
        return f"Summary of `{p.name}` (single-shot, ~{n_tokens_est:,} tokens in {n_chars:,} chars; model context {model_ctx:,}):\n\n{summary}"

    max_workers = min(n_chunks, 8)
    chunk_summaries: list[str | None] = [None] * n_chunks

    def _do_chunk(i_text):
        i, text = i_text
        return i, _summarize_chunk_via_llm(text, focus, config, mode="map", chunk_idx=i + 1, total_chunks=n_chunks)

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for i, summary_text in ex.map(_do_chunk, enumerate(chunks)):
            chunk_summaries[i] = summary_text

    try:
        reduce_cap = int(config.get("summarize_reduce_max_input_chars", _DEFAULT_SUMMARIZE_REDUCE_INPUT_CHARS))
    except (TypeError, ValueError):
        reduce_cap = _DEFAULT_SUMMARIZE_REDUCE_INPUT_CHARS
    reduce_cap = max(2_000, reduce_cap)
    merged_parts: list[str] = []
    merged_chars = 0
    included_chunks = 0
    failed_chunks = 0
    last_chunk_clipped = False
    for i, summary_text in enumerate(chunk_summaries):
        if _is_failed_chunk(summary_text):
            failed_chunks += 1
            continue
        if merged_chars >= reduce_cap:
            break
        part = f"=== Chunk {i + 1}/{n_chunks} ===\n{summary_text}\n\n"
        remaining = reduce_cap - merged_chars
        merged_parts.append(part[:remaining])
        merged_chars += min(len(part), remaining)
        included_chunks += 1
        if len(part) > remaining:
            last_chunk_clipped = True
            break

    if included_chunks == 0:
        return f"Error: summarizing `{p.name}` failed — all {n_chunks} chunk summaries errored (model/provider issue). Retry, or summarize a narrower range."

    merged_input = "".join(merged_parts)
    final = _summarize_chunk_via_llm(merged_input, focus, config, mode="reduce")
    if _is_failed_chunk(final):
        return f"Error: summarizing `{p.name}` failed at the reduce stage — {final}. Summarize a narrower range, or raise summarize_reduce_max_input_chars."

    cap_dropped = n_chunks - included_chunks - failed_chunks
    if included_chunks < n_chunks or last_chunk_clipped:
        reasons = []
        if failed_chunks:
            reasons.append(f"{failed_chunks} failed to summarize")
        if cap_dropped:
            reasons.append(f"{cap_dropped} dropped at the {reduce_cap:,}-char reduce cap")
        if last_chunk_clipped:
            reasons.append("the last included summary was clipped")
        coverage = f"{included_chunks}/{n_chunks} chunks merged"
        detail = "; ".join(reasons) if reasons else "coverage incomplete"
        hint = "raise summarize_reduce_max_input_chars or summarize a narrower range for full coverage" if (cap_dropped or last_chunk_clipped) else "retry, or summarize a narrower range"
        coverage_notice = f"\n\n[... incomplete coverage: {detail}; this summary may omit parts of the file — {hint} ...]"
    else:
        coverage = f"{n_chunks} chunks"
        coverage_notice = ""

    return f"Summary of `{p.name}` (multi-agent map-reduce: {coverage}, ~{n_tokens_est:,} tokens in {n_chars:,} chars; model context {model_ctx:,}; {max_workers} parallel workers):\n\n{final}{coverage_notice}"


# ── Read router table ───────────────────────────────────────────────────

def _route_raster(p: Path, /, *, config: dict, raster=None, **_):
    return inspect_geotiff(p, config=config, raster=raster)


def _route_vector(p: Path, /, *, config: dict, vector=None, limit=None, max_rows=None,
                  max_output_chars=_DEFAULT_READ_MAX_OUTPUT_CHARS, **_):
    row_limit = limit if limit is not None else max_rows if max_rows is not None else 10
    return inspect_shapefile(p, limit=row_limit, vector=vector, config=config,
                             max_output_chars=max_output_chars)


def _route_spreadsheet(p: Path, /, *, config: dict, sheet=None, limit=None, max_rows=None,
                       max_col_width=200, mode=None, **_):
    return _read_excel({"file_path": str(p), "sheet": sheet, "limit": limit, "max_rows": max_rows,
                        "max_col_width": max_col_width, "mode": mode or "auto"}, config)


def _route_image(p: Path, /, *, config: dict, mode=None, language=None, **_):
    img_mode = mode if mode in ("both", "ocr", "visual") else "both"
    return _read_image({"file_path": str(p), "mode": img_mode, "language": language}, config)


def _route_pdf(p: Path, /, *, config: dict, pages=None, **_):
    return _read_pdf({"file_path": str(p), "pages": pages}, config)


def _route_docx(p: Path, /, *, config: dict, pages=None, **_):
    return _read_office_doc({"file_path": str(p), "pages": pages}, config)


def _summarize_ndarray(name: str, arr, *, np) -> list[str]:
    lines = [f"- `{name}`: shape={tuple(arr.shape)}, dtype={arr.dtype}, ndim={arr.ndim}, size={arr.size:,}"]
    if arr.size == 0:
        lines.append("  stats: (empty array)")
        return lines

    sampled = False
    if arr.size > 1_000_000:
        step = max(1, arr.size // 200_000)
        # ravel(order='K') stays a zero-copy view on Fortran-contiguous mmap arrays.
        sample = np.asarray(arr.ravel(order="K")[::step])
        sampled = True
        preview_n = min(16, arr.size)
        if arr.flags["C_CONTIGUOUS"] or arr.ndim <= 1:
            preview_slice = arr.reshape(-1)[:preview_n]
        else:
            preview_slice = arr[np.unravel_index(np.arange(preview_n), arr.shape)]
    else:
        flat = arr.reshape(-1)
        sample = np.asarray(flat)
        preview_slice = flat[:16]

    if np.issubdtype(arr.dtype, np.number) and not np.issubdtype(arr.dtype, np.complexfloating):
        sample_f = sample.astype(np.float64, copy=False)
        nan_count = int(np.isnan(sample_f).sum())
        inf_count = int(np.isinf(sample_f).sum())
        finite = sample_f[np.isfinite(sample_f)]
        scope_tag = f"sampled {sample.size:,}/{arr.size:,}" if sampled else "exact"
        if finite.size > 0:
            lines.append(
                f"  stats ({scope_tag}): min={float(finite.min()):.6g}, max={float(finite.max()):.6g}, "
                f"mean={float(finite.mean()):.6g}, std={float(finite.std()):.6g}, "
                f"nan={nan_count:,}, inf={inf_count:,}"
            )
        else:
            lines.append(f"  stats ({scope_tag}): no finite values (nan={nan_count:,}, inf={inf_count:,})")
    elif np.issubdtype(arr.dtype, np.bool_):
        true_count = int(sample.sum())
        scope_tag = f"sampled {sample.size:,}/{arr.size:,}" if sampled else "exact"
        lines.append(f"  stats ({scope_tag}): True={true_count:,}, False={sample.size - true_count:,}")

    preview_items = []
    for v in preview_slice:
        py_v = v.item() if hasattr(v, "item") else v
        preview_items.append(repr(py_v))
    suffix = ", ..." if arr.size > 16 else ""
    lines.append(f"  sample (first {min(16, arr.size)}): [{', '.join(preview_items)}{suffix}]")
    return lines


def _route_numpy(p: Path, /, *, max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS, **_) -> str | ToolOutcome:
    """Safely inspect .npy/.npz metadata, statistics, and bounded samples with allow_pickle=False."""
    try:
        import numpy as np
    except ImportError:
        return ToolOutcome("NumPy reading requires numpy.", "error", "missing_dependency")

    ext = p.suffix.lower()
    cap = max(1, int(max_output_chars or _DEFAULT_READ_MAX_OUTPUT_CHARS))
    try:
        size_bytes = p.stat().st_size
        if ext == ".npy":
            try:
                arr = np.load(str(p), mmap_mode="r", allow_pickle=False)
            except ValueError as exc:
                lower = str(exc).lower()
                if "pickle" in lower or "object arrays" in lower or "python objects" in lower:
                    return ToolOutcome(
                        f"Error: '{p.name}' contains Python object/pickle data which is blocked for security (allow_pickle=False).",
                        "error",
                        "unsafe_pickle_array",
                    )
                raise
            try:
                lines = [f"NumPy Array: {p.name} ({size_bytes:,} bytes)", *_summarize_ndarray("array", arr, np=np)]
            finally:
                del arr
            return "\n".join(lines)[:cap]

        import zipfile
        try:
            with zipfile.ZipFile(p, "r") as zf:
                infos = zf.infolist()
                if len(infos) > 500 or sum(i.file_size for i in infos) > 256 * 1024 * 1024:
                    return ToolOutcome(
                        f"Error: '{p.name}' exceeds .npz inspection safety budget (>500 arrays or >256 MiB uncompressed).",
                        "error",
                        "archive_budget_exceeded",
                    )
                if any(i.flag_bits & 1 for i in infos):
                    return ToolOutcome(f"Error: '{p.name}' contains encrypted entries.", "error", "encrypted_document")
        except zipfile.BadZipFile:
            return ToolOutcome(f"Error: '{p.name}' is not a valid .npz archive.", "error", "invalid_zip")

        with np.load(str(p), allow_pickle=False) as archive:
            keys = list(archive.files)
            lines = [f"NumPy Archive (.npz): {p.name} ({size_bytes:,} bytes, {len(keys)} arrays)"]
            total_chars = len(lines[0]) + 1
            for key in keys[:50]:
                try:
                    arr = archive[key]
                except ValueError as exc:
                    if "pickle" in str(exc).lower() or "object arrays" in str(exc).lower():
                        msg = f"- `{key}`: [blocked: contains Python object/pickle data (allow_pickle=False)]"
                    else:
                        msg = f"- `{key}`: [error: {type(exc).__name__}: {exc}]"
                    lines.append(msg)
                    total_chars += len(msg) + 1
                    continue
                added = _summarize_ndarray(key, arr, np=np)
                del arr
                lines.extend(added)
                total_chars += sum(len(line) + 1 for line in added)
                if total_chars > cap:
                    lines.append("... [output truncated to protect context budget]")
                    break
            if len(keys) > 50:
                lines.append(f"... ({len(keys) - 50} more arrays omitted)")
            return "\n".join(lines)[:cap]
    except Exception as exc:
        return ToolOutcome(f"Error reading {ext} file {p.name}: {type(exc).__name__}: {exc}", "error", "numpy_read_error")


def _route_zip(p: Path, /, *, limit=None, max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS, **_) -> str | ToolOutcome:
    """Safely list and classify contents of a ZIP archive without extracting."""
    import zipfile

    cap = max(1, int(max_output_chars or _DEFAULT_READ_MAX_OUTPUT_CHARS))
    max_entries = max(1, min(int(limit), 500)) if limit is not None else 200
    try:
        file_size = p.stat().st_size
        with zipfile.ZipFile(p, "r") as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile:
        return ToolOutcome(
            f"Error: '{p.name}' is not a valid ZIP archive. Use `Bash` with `file` or `unzip -l` to inspect.",
            "error",
            "invalid_zip",
        )
    except Exception as exc:
        return ToolOutcome(f"Error inspecting ZIP {p.name}: {type(exc).__name__}: {exc}", "error", "zip_read_error")

    files = [i for i in infos if not i.is_dir()]
    dirs = len(infos) - len(files)
    total_uncompressed = sum(i.file_size for i in files)
    total_compressed = sum(i.compress_size for i in files)
    encrypted = sum(1 for i in infos if i.flag_bits & 1)
    suspicious_paths = [
        i.filename for i in infos
        if i.filename.startswith(("/", "\\")) or ".." in Path(i.filename).parts
    ]

    categories: dict[str, int] = {}
    for item in files:
        suf = Path(item.filename).suffix.lower()
        if suf in {".shp", ".shx", ".dbf", ".prj", ".cpg", ".geojson", ".kml", ".gpx", ".gpkg"}:
            categories["GIS Vector"] = categories.get("GIS Vector", 0) + 1
        elif suf in {".tif", ".tiff", ".geotiff", ".dem", ".hgt", ".asc"}:
            categories["Raster"] = categories.get("Raster", 0) + 1
        elif suf in {".csv", ".tsv", ".xlsx", ".xls", ".parquet"}:
            categories["Tabular"] = categories.get("Tabular", 0) + 1
        elif suf in {".pdf", ".docx", ".pptx", ".md", ".txt"}:
            categories["Document/Text"] = categories.get("Document/Text", 0) + 1
        elif suf in {".npy", ".npz", ".nc", ".h5", ".hdf"}:
            categories["Scientific Array"] = categories.get("Scientific Array", 0) + 1

    lines = [
        f"ZIP Archive (read-only listing): {p.name} ({file_size:,} bytes)",
        f"Entries: {len(files)} files, {dirs} dirs | Compressed: {total_compressed:,} B | Uncompressed: {total_uncompressed:,} B",
    ]
    if categories:
        lines.append("Detected content types: " + ", ".join(f"{k} ({v})" for k, v in sorted(categories.items())))
    if encrypted:
        lines.append(f"Warning: {encrypted} encrypted entry/entries present.")
    if total_compressed > 0 and total_uncompressed / max(1, total_compressed) > 100 and total_uncompressed > 16 * 1024 * 1024:
        lines.append("Warning: high compression ratio (>100x); inspect sizes carefully before extracting.")
    if suspicious_paths:
        lines.append(f"Security warning: {len(suspicious_paths)} path(s) contain leading '/' or '..' traversal segments.")

    lines.append("")
    lines.append(f"Contents (showing up to {min(max_entries, len(infos))} of {len(infos)}):")
    for item in infos[:max_entries]:
        kind_tag = "[DIR]" if item.is_dir() else f"{item.file_size:,} B (comp {item.compress_size:,} B)"
        enc_tag = " [ENC]" if item.flag_bits & 1 else ""
        lines.append(f"  {item.filename}  —  {kind_tag}{enc_tag}")
    if len(infos) > max_entries:
        lines.append(f"  ... ({len(infos) - max_entries} more entries; pass higher `limit` up to 500 or use `Bash` `unzip -l`)")

    out = "\n".join(lines)
    return out[:cap]


def _route_scientific(p: Path, /, *, max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS, **_):
    from jjkingcode.tools.scientific import inspect_hdf5, inspect_netcdf

    if p.suffix.lower() == ".nc":
        return inspect_netcdf(p, max_output_chars=max_output_chars)
    return inspect_hdf5(p, max_output_chars=max_output_chars)


def _route_parquet(
    p: Path,
    /,
    *,
    limit=None,
    max_rows=None,
    mode=None,
    max_col_width: int = 200,
    max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS,
    **_,
):
    from jjkingcode.tools.scientific import inspect_parquet

    row_limit = limit if limit is not None else max_rows if max_rows is not None else 25
    return inspect_parquet(
        p,
        max_rows=int(row_limit),
        mode=mode or "auto",
        max_col_width=int(max_col_width or 200),
        max_output_chars=int(max_output_chars or _DEFAULT_READ_MAX_OUTPUT_CHARS),
    )


_AUDIO_CACHE_MAX_ENTRIES = 200
_AUDIO_NATIVE_B64_LIMIT = 24 * 1024 * 1024


def _audio_cache_dir() -> Path:
    custom = os.environ.get("JJKINGCODE_AUDIO_CACHE_DIR", "").strip()
    if custom:
        return Path(custom)
    return Path.home() / ".jjkingcode" / "cache" / "audio_transcripts"


def _build_audio_cache_key(file_sha256: str, backend, cfg: dict, pub: dict, plan: dict) -> str:
    """Build a secret-free content-addressed cache key driven dynamically by backend metadata."""
    import json
    from jjkingcode.voice.keyterms import resolve_speech_keyterms

    _, target_fp = backend.target_info(cfg)
    active_model = str(pub.get("active_model") or plan.get("local_engine") or "")
    if backend.hotword_mode != "none" and backend.hotword_limit > 0:
        keyterms = resolve_speech_keyterms(cfg, cloud=backend.cloud, limit=backend.hotword_limit)
    else:
        keyterms = []
    payload = json.dumps(
        {
            "v": 1,
            "file_sha256": file_sha256,
            "backend_id": backend.id,
            "target_fp": target_fp,
            "active_model": active_model,
            "keyterms": keyterms,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_audio_cache(cache_key: str) -> dict | None:
    import json

    cache_file = _audio_cache_dir() / f"{cache_key}.json"
    try:
        if not cache_file.is_file():
            return None
        obj = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(obj, dict) and isinstance(obj.get("text"), str):
            return obj
    except (OSError, ValueError, TypeError):
        return None
    return None


def _save_audio_cache(cache_key: str, payload: dict) -> None:
    import json
    import tempfile

    cache_dir = _audio_cache_dir()
    safe_record = {
        "text": str(payload.get("text") or ""),
        "segments": payload.get("segments") if isinstance(payload.get("segments"), list) else [],
        "model": str(payload.get("model") or ""),
        "processor": str(payload.get("processor") or ""),
        "backend_id": str(payload.get("backend_id") or ""),
        "backend_label": str(payload.get("backend_label") or ""),
    }
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(cache_dir, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_asr_", suffix=".json", dir=str(cache_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(safe_record, fh, ensure_ascii=False)
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
            os.replace(tmp_name, cache_dir / f"{cache_key}.json")
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        # Best-effort LRU-ish pruning by mtime beyond _AUDIO_CACHE_MAX_ENTRIES
        entries = list(cache_dir.glob("*.json"))
        if len(entries) > _AUDIO_CACHE_MAX_ENTRIES:
            entries.sort(key=lambda item: item.stat().st_mtime, reverse=True)
            for stale in entries[_AUDIO_CACHE_MAX_ENTRIES:]:
                try:
                    stale.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _format_audio_timestamp(sec: float) -> str:
    sec = max(0.0, float(sec))
    total_mins = int(sec // 60)
    rem_sec = sec - total_mins * 60
    if total_mins >= 60:
        hours = total_mins // 60
        mins = total_mins % 60
        return f"{hours}:{mins:02d}:{rem_sec:04.1f}"
    return f"{total_mins:02d}:{rem_sec:04.1f}"


def _format_transcript_lines(asr_res: dict) -> list[str]:
    segments = asr_res.get("segments")
    if isinstance(segments, list) and segments:
        lines: list[str] = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            raw_text = seg.get("raw") if isinstance(seg.get("raw"), str) else seg.get("text")
            if not isinstance(raw_text, str):
                continue
            text_clean = raw_text.strip()
            if not text_clean:
                continue
            start_s = seg.get("start_seconds")
            end_s = seg.get("end_seconds")
            if start_s is None and isinstance(seg.get("timestamp_ms"), (int, float)):
                start_s = float(seg["timestamp_ms"]) / 1000.0
            if end_s is None and isinstance(seg.get("end_ms"), (int, float)):
                end_s = float(seg["end_ms"]) / 1000.0
            if isinstance(start_s, (int, float)) and isinstance(end_s, (int, float)):
                prefix = f"[{_format_audio_timestamp(start_s)}–{_format_audio_timestamp(end_s)}] "
            elif isinstance(start_s, (int, float)):
                prefix = f"[{_format_audio_timestamp(start_s)}] "
            else:
                prefix = ""
            lines.append(f"{prefix}{text_clean}")
        if lines:
            return lines
    full_text = str(asr_res.get("text") or "").strip()
    if not full_text:
        return []
    return [line for line in full_text.splitlines() if line.strip()] or [full_text]


def _route_audio(
    p: Path,
    /,
    *,
    config: dict | None = None,
    offset=None,
    limit=None,
    max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS,
    **_,
) -> str | ToolOutcome:
    """Read & transcribe workspace audio via the configured 6-tier speech routing stack."""
    from jjkingcode.common.media import MediaError
    from jjkingcode.voice.asr_backends import BACKENDS, active_backend
    from jjkingcode.voice.audio_routing import resolve_file_audio_plan
    from jjkingcode.voice.stt import MAX_AUDIO_FILE_BYTES, _audio_file_to_compact_audio

    try:
        info = p.stat()
        if not stat.S_ISREG(info.st_mode):
            return ToolOutcome("Error: Read requires a regular file.", "error", "unsupported_file_type")
        file_size = info.st_size
    except OSError as exc:
        return ToolOutcome(f"Error inspecting audio file {p.name}: {exc}", "error", "filesystem_error")

    if file_size <= 0 or file_size > MAX_AUDIO_FILE_BYTES:
        return ToolOutcome(
            f"Error: audio file `{p.name}` size ({file_size:,} bytes) must be between 1 byte and {MAX_AUDIO_FILE_BYTES:,} bytes.",
            "error",
            "invalid_audio",
        )

    try:
        data = p.read_bytes()
    except OSError as exc:
        return ToolOutcome(f"Error reading audio file {p.name}: {exc}", "error", "filesystem_error")

    cfg = config if isinstance(config, dict) else {}

    # Explicit cloud fail-fast: never silently degrade an explicitly chosen cloud file ASR to local X-ASR/SenseVoice.
    selected_rec = active_backend(cfg, mode="recording")
    if selected_rec is not None and selected_rec.cloud:
        rec_pub = selected_rec.public(cfg, mode="recording")
        if not rec_pub.get("ready"):
            if not rec_pub.get("configured"):
                detail = f"尚未配置 {selected_rec.label} 的语音凭证"
            elif not rec_pub.get("sdk_available"):
                detail = f"{selected_rec.label} 所需运行依赖未就绪"
            else:
                detail = str(rec_pub.get("reason") or f"{selected_rec.label} 当前不可用")
            return ToolOutcome(
                f"已选择云端语音引擎「{selected_rec.label}」，但{detail}。未自动回退到本地语音，请在设置中补全凭证后重试。",
                "error",
                "cloud_asr_not_ready",
            )

    with_tools = not bool(cfg.get("no_tools"))
    plan = resolve_file_audio_plan(cfg, with_tools=with_tools)
    if plan["mode"] == "unavailable":
        return ToolOutcome(plan["reason"], "error", "audio_routing_unavailable")

    asr_res: dict | None = None
    asr_warning: str | None = None
    cache_hit = False
    engine_display = ""
    backend_id = plan.get("asr_backend")

    if backend_id:
        backend = BACKENDS[backend_id]
        pub = backend.public(cfg, mode="recording")
        file_sha256 = hashlib.sha256(data).hexdigest()
        cache_key = _build_audio_cache_key(file_sha256, backend, cfg, pub, plan)
        cached = _load_audio_cache(cache_key)
        if cached is not None:
            asr_res = cached
            cache_hit = True
        else:
            try:
                asr_res = backend.transcribe(p.name, data, dict(cfg))
                _save_audio_cache(
                    cache_key,
                    {
                        **asr_res,
                        "backend_id": backend.id,
                        "backend_label": backend.label,
                    },
                )
            except MediaError as exc:
                if backend.cloud:
                    return ToolOutcome(
                        f"云端语音转写失败（{backend.label}）：{exc.message}。未自动回退到本地语音，请核对配置或稍后重试。",
                        "error",
                        exc.code,
                    )
                if not plan["attach_audio"]:
                    return ToolOutcome(f"本地语音转写失败：{exc.message}", "error", exc.code)
                asr_warning = exc.message

        model_tag = str(
            (asr_res or {}).get("model")
            or pub.get("active_model")
            or plan.get("local_engine")
            or ""
        ).strip()
        engine_display = f"{backend.label} ({model_tag})" if model_tag else backend.label

    meta: dict = {
        "_skip_tool_cache": True,
        "audio_mode": plan["mode"],
        "asr_backend": backend_id,
        "cache_hit": cache_hit,
    }

    attached_raw = False
    attach_warning: str | None = None
    if plan["attach_audio"]:
        try:
            compact_bytes, fmt = _audio_file_to_compact_audio(data, p.suffix.lower())
            b64 = base64.b64encode(compact_bytes).decode("ascii")
            if len(b64) <= _AUDIO_NATIVE_B64_LIMIT:
                meta["_native_audio"] = {"data": b64, "format": fmt}
                attached_raw = True
            else:
                attach_warning = "压缩后音频仍超过单轮原生音频体积上限"
        except MediaError as exc:
            if asr_res is None:
                return ToolOutcome(exc.message, "error", exc.code)
            attach_warning = exc.message

    cache_tag = "n/a" if not backend_id else ("hit" if cache_hit else "miss")
    header_lines = [
        f"Audio Transcript: {p.name} ({file_size:,} bytes)",
        f"Routing: mode={plan['mode']} | engine={engine_display or 'native-multimodal'} | cache={cache_tag} | native_audio={'attached' if attached_raw else 'none'}",
    ]
    if attached_raw and asr_res is not None:
        header_lines.append("Note: Raw audio is attached to the next model turn for cross-checking domain terms, numbers, and names.")
    elif attached_raw:
        header_lines.append("Note: Raw audio is attached directly to the multimodal model (no separate ASR backend configured).")
    if asr_warning:
        header_lines.append(f"ASR Warning: {asr_warning}")
    if attach_warning:
        header_lines.append(f"Native Audio Warning: {attach_warning}")

    body_lines = _format_transcript_lines(asr_res) if asr_res is not None else []
    total_lines = len(body_lines)
    slice_info = ""

    if body_lines and (offset is not None or limit is not None):
        start_idx = max(0, int(offset)) if offset is not None else 0
        if start_idx >= total_lines:
            body_lines = []
            slice_info = f"Showing lines {total_lines + 1}-{total_lines} of {total_lines} (offset past end)"
        else:
            if limit is not None:
                end_idx = min(total_lines, start_idx + max(1, int(limit)))
            else:
                end_idx = total_lines
            body_lines = body_lines[start_idx:end_idx]
            slice_info = f"Showing lines {start_idx + 1}-{end_idx} of {total_lines}"

    if slice_info:
        header_lines.append(slice_info)

    body_text = "\n".join(body_lines) if body_lines else ("(direct audio attached; no transcript text)" if attached_raw else "(empty transcript)")
    out = "\n".join(header_lines) + "\n\n" + body_text

    cap = max(1, int(max_output_chars or _DEFAULT_READ_MAX_OUTPUT_CHARS))
    truncated = len(out) > cap
    if truncated:
        notice = (
            f"\n\n[... transcript truncated to {cap:,} chars; "
            f"call Read(file_path='{p}', offset=..., limit=...) to inspect remaining lines ...]"
        )
        if len(notice) < cap:
            out = out[: cap - len(notice)] + notice
        else:
            out = out[:cap]

    return ToolOutcome(out, "success", truncated=truncated, meta=meta)


_READ_ROUTERS = {
    **dict.fromkeys(_PURE_BINARY_EXTS, _actionable_binary_error),
    **dict.fromkeys(_AUDIO_EXTS, _route_audio),
    **dict.fromkeys(_RASTER_EXTS, _route_raster),
    **dict.fromkeys(_VECTOR_EXTS, _route_vector),
    **dict.fromkeys(_SPREADSHEET_EXTS, _route_spreadsheet),
    **dict.fromkeys(_IMAGE_EXTS, _route_image),
    ".pdf": _route_pdf,
    ".docx": _route_docx,
    ".pptx": _route_docx,
    ".npy": _route_numpy,
    ".npz": _route_numpy,
    ".zip": _route_zip,
    ".nc": _route_scientific,
    ".h5": _route_scientific,
    ".hdf": _route_scientific,
    ".parquet": _route_parquet,
}
_TEXT_OVERRIDE_EXTS = {".csv", ".tsv", ".geojson", ".kml", ".gpx"}
_STRUCTURED_SUMMARY_EXTS = frozenset({".json", ".yaml", ".yml", ".xml", ".sql"})
_GLOB_SKIP_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__"})


def _route_structured_summary(
    p: Path, /, *, max_output_chars: int = _DEFAULT_READ_MAX_OUTPUT_CHARS, **_
) -> str | ToolOutcome:
    """Summarize structured text datasets (.json, .yaml, .yml, .xml, .sql)."""
    import json
    import re
    import xml.etree.ElementTree as ET

    try:
        info = p.stat()
        if not stat.S_ISREG(info.st_mode):
            return ToolOutcome("Error: Read requires a regular file.", "error", "unsupported_file_type")
        file_size = info.st_size
        sample_limit = _DEFAULT_READ_SCAN_MAX_BYTES
        with p.open("rb") as f:
            raw = f.read(sample_limit)
        if _is_binary_bytes(raw[:1024]):
            return _actionable_binary_error(p)
        truncated = file_size > sample_limit
        text = raw.decode("utf-8-sig", errors="replace")
        line_count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
        ext = p.suffix.lower()
        parts = [f"Structured Summary: {p.name} ({ext}, {file_size:,} bytes, {'~' if truncated else ''}{line_count:,} lines{' (sampled first 2 MiB)' if truncated else ''})"]

        if ext == ".json" and not truncated:
            try:
                data = json.loads(text)
                if isinstance(data, dict):
                    parts.append(f"Root type: object ({len(data)} top-level keys)")
                    key_lines = [f"  - {k}: {type(v).__name__}" for k, v in islice(data.items(), 30)]
                    if key_lines:
                        parts.append("Top-level keys:\n" + "\n".join(key_lines))
                elif isinstance(data, list):
                    elem_types = {}
                    sample_keys = set()
                    for item in data[:200]:
                        tname = type(item).__name__
                        elem_types[tname] = elem_types.get(tname, 0) + 1
                        if isinstance(item, dict):
                            sample_keys.update(item.keys())
                    parts.append(f"Root type: array ({len(data)} elements; sampled element types: {elem_types})")
                    if sample_keys:
                        parts.append("Sample object keys: " + ", ".join(heapq.nsmallest(30, sample_keys)))
                else:
                    parts.append(f"Root type: {type(data).__name__}")
            except Exception:
                pass
        elif ext in (".yaml", ".yml") and not truncated:
            try:
                import yaml
                data = yaml.safe_load(text)
                if isinstance(data, dict):
                    parts.append(f"Root type: mapping ({len(data)} top-level keys: {', '.join(map(str, islice(data, 30)))})")
                elif isinstance(data, list):
                    parts.append(f"Root type: sequence ({len(data)} items)")
                elif data is not None:
                    parts.append(f"Root type: {type(data).__name__}")
            except Exception:
                pass
        elif ext == ".xml" and not truncated and "<!ENTITY" not in text:
            try:
                root = ET.fromstring(text)
                child_counts: dict[str, int] = {}
                for child in root:
                    child_counts[child.tag] = child_counts.get(child.tag, 0) + 1
                parts.append(f"Root element: <{root.tag}> ({len(root)} direct children)")
                if child_counts:
                    parts.append("Direct child tags: " + ", ".join(f"<{k}> x{v}" for k, v in islice(child_counts.items(), 25)))
            except Exception:
                pass
        elif ext == ".sql":
            stmt_counts: dict[str, int] = {}
            for m in re.finditer(r"^[^\S\n]*(CREATE|INSERT|SELECT|UPDATE|DELETE|ALTER|DROP|WITH)\b", text, re.IGNORECASE | re.MULTILINE):
                kw = m.group(1).upper()
                stmt_counts[kw] = stmt_counts.get(kw, 0) + 1
            if stmt_counts:
                parts.append("SQL statements detected: " + ", ".join(f"{k}: {v}" for k, v in sorted(stmt_counts.items())))

        cap = max(1, int(max_output_chars or _DEFAULT_READ_MAX_OUTPUT_CHARS))
        # Joining 25 CRLF lines with LF can remove up to 25 characters.
        preview_lines = text[:cap + 25].splitlines()[:25]
        if preview_lines:
            parts.append("Preview (first 25 lines):\n" + "\n".join(preview_lines))
        return "\n\n".join(parts)[:cap]
    except Exception as e:
        return ToolOutcome(f"Error: {e}", "error", "filesystem_error")


def _is_aaigrid_file(p: Path) -> bool:
    from jjkingcode.common.raster_formats import is_aaigrid_header

    try:
        with p.open("rb") as fh:
            return is_aaigrid_header(fh.read(1024))
    except OSError:
        return False


def _read_router(p: Path, params: dict):
    ext = p.suffix.lower()
    raw = params.get('mode') == 'raw' or params.get('offset') is not None
    if params.get('force') or (raw and ext in _TEXT_OVERRIDE_EXTS):
        return _read_text_slice
    if ext == ".asc":
        if not raw and _is_aaigrid_file(p):
            return _route_raster
        return _read_text_slice
    if params.get('mode') == 'summary' and not raw and ext in _STRUCTURED_SUMMARY_EXTS:
        return _route_structured_summary
    return _READ_ROUTERS.get(ext, _read_text_slice)


def read_requires_fresh_preview(params: dict, config: dict) -> bool:
    """Parsed media/GIS reads remain cacheable; text previews bind edits to a version."""
    path = params.get('file_path')
    if not isinstance(path, str) or not path:
        return True
    try:
        base = Path(config.get('_worktree_cwd') or Path.cwd())
        return _read_router((base / path).resolve(), params) is _read_text_slice
    except (OSError, RuntimeError, ValueError):
        return True


def _read(file_path: str, **kwargs) -> str | ToolOutcome:
    """Validate shared read options, then delegate to the format reader."""
    p = Path(file_path)
    if not p.exists():
        return ToolOutcome(f"Error: file not found: {file_path}", "error", "file_not_found")
    if p.is_dir() and p.suffix.lower() != ".gdb":
        return ToolOutcome(f"Error: {file_path} is a directory", "error", "not_a_file")

    ext = p.suffix.lower()
    force = kwargs.get("force", False)
    raw = kwargs.get("mode") == "raw" or kwargs.get("offset") is not None
    is_raster_target = ext in _RASTER_EXTS or (ext == ".asc" and _is_aaigrid_file(p))
    if kwargs.get("raster") is not None and (not is_raster_target or force):
        return ToolOutcome("Error: raster options require a raster file and force=False", "error", "invalid_raster_options")
    if kwargs.get("vector") is not None and (ext not in _VECTOR_EXTS or force or raw):
        return ToolOutcome("Error: vector options require a supported vector file without force/raw/offset", "error", "invalid_vector_options")

    config = kwargs.get("config")
    kwargs["config"] = config if isinstance(config, dict) else {}
    return _read_router(p, kwargs)(p, **kwargs)


# ── Write / Edit / Glob ───────────────────────────────────────────────────

def _write(file_path: str, content: str, *, config: dict) -> str:
    p = Path(file_path)
    try:
        before, after = file_state.mutate_text(
            file_path, config, lambda old: file_state.replacement_text(old, content), create=True)
        if before is None:
            return f"Created {file_path} ({len(after.splitlines())} lines)"
        diff = generate_unified_diff(before, after, p.name)
        if not diff:
            return f"No changes in {file_path}"
        return f"File updated — {file_path}:\n\n{maybe_truncate_diff(diff)}"
    except file_state.FileEditError as e:
        return ToolOutcome(f"Error: {e}", "error", e.code)
    except (OSError, UnicodeError, TypeError) as e:
        return ToolOutcome(f"Error: {type(e).__name__} writing {p.name}", "error", "filesystem_error")


def _edit(file_path: str, old_string: str, new_string: str, replace_all: bool = False, *, config: dict) -> str:
    p = Path(file_path)
    try:
        before, after = file_state.mutate_text(
            file_path, config, lambda old: file_state.edit_text(old, old_string, new_string, replace_all), create=False)
        diff = generate_unified_diff(before, after, p.name)
        return f"Changes applied to {p.name}:\n\n{maybe_truncate_diff(diff)}" if diff else f"No changes in {file_path}"
    except file_state.FileEditError as e:
        return ToolOutcome(f"Error: {e}", "error", e.code)
    except (OSError, UnicodeError, TypeError) as e:
        return ToolOutcome(f"Error: {type(e).__name__} editing {p.name}", "error", "filesystem_error")


def _compile_glob_regex(pattern: str):
    """Compile a relative POSIX glob pattern (supporting **) into a regex."""
    import re
    norm = pattern.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return None
    i, n = 0, len(norm)
    parts = ["^"]
    while i < n:
        c = norm[i]
        if c == "*":
            if i + 1 < n and norm[i + 1] == "*":
                if i + 2 < n and norm[i + 2] == "/":
                    parts.append("(?:.*/)?")
                    i += 3
                    continue
                parts.append(".*")
                i += 2
                continue
            parts.append("[^/]*")
            i += 1
        elif c == "?":
            parts.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and norm[j] == "!":
                j += 1
            if j < n and norm[j] == "]":
                j += 1
            while j < n and norm[j] != "]":
                j += 1
            if j >= n:
                parts.append(re.escape(c))
                i += 1
            else:
                stuff = norm[i + 1:j]
                if stuff.startswith("!"):
                    stuff = "^" + stuff[1:]
                elif stuff.startswith("^"):
                    stuff = "\\" + stuff
                parts.append(f"[{stuff}]")
                i = j + 1
        else:
            parts.append(re.escape(c))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def _glob(pattern: str, path: str = None, cwd: str = None, config: dict | None = None) -> str:
    from jjkingcode.tools.security import _is_secret_name, make_path_checker

    base = Path(path) if path else (Path(cwd) if cwd else Path.cwd())
    try:
        checker = make_path_checker(config, read_only=True) if config is not None else None
        if checker is not None:
            denied = checker.check_path(base)
            if denied:
                return ToolOutcome(denied, "error", "permission_denied")

        skip_dirs = {d for d in _GLOB_SKIP_DIRS if d not in pattern and d not in base.parts}
        norm_pat = pattern.replace("\\", "/")
        use_pruned_walk = (
            bool(skip_dirs)
            and base.is_dir()
            and not norm_pat.startswith("/")
            and ".." not in Path(norm_pat).parts
            and "**" in norm_pat
        )

        rx = _compile_glob_regex(norm_pat) if use_pruned_walk else None
        if rx is not None:
            clean_pat = norm_pat
            while clean_pat.startswith("./"):
                clean_pat = clean_pat[2:]

            prefix_parts: list[str] = []
            for seg in clean_pat.split("/"):
                if not seg or seg == "." or any(ch in seg for ch in "*?["):
                    break
                prefix_parts.append(seg)

            walk_root = base
            for seg in prefix_parts:
                if seg in skip_dirs:
                    return "No files matched"
                walk_root = walk_root / seg
                if walk_root.is_symlink() or not walk_root.is_dir():
                    return "No files matched"

            leaf_pat = clean_pat[clean_pat.rfind("/") + 1:]
            last_meta = max(leaf_pat.rfind("*"), leaf_pat.rfind("?"), leaf_pat.rfind("]"), leaf_pat.rfind("["))
            req_suffix = leaf_pat[last_meta + 1:] if last_meta >= 0 else leaf_pat

            start_prefix = "/".join(prefix_parts) + "/" if prefix_parts else ""
            resolved_start = walk_root.resolve()
            if checker is not None and checker.dir_fully_denied(resolved_start):
                return "No files matched"
            start_clean = True if checker is None else checker.dir_is_clean_root(resolved_start)
            check_env = checker is not None and not checker.no_sandbox

            matches: list[Path] = []
            limit = 500
            normcase = os.path.normcase
            # Stack items: (directory, resolved_dir, rel_prefix, is_clean_dir)
            # Visiting files and subdirs interleaved in normcase-sorted order emits
            # Path objects in strictly ascending PurePath order, allowing early exit at 500.
            def walk_sorted(directory: Path, resolved_dir: Path, rel_prefix: str, is_clean: bool) -> bool:
                try:
                    with os.scandir(directory) as it:
                        entries = sorted(it, key=lambda e: normcase(e.name))
                except OSError:
                    return False

                for entry in entries:
                    name = entry.name
                    try:
                        is_dir = entry.is_dir(follow_symlinks=True)
                    except OSError:
                        is_dir = False
                    if is_dir:
                        if name in skip_dirs:
                            continue
                        try:
                            if entry.is_symlink():
                                continue
                        except OSError:
                            continue
                        sub_dir = directory / name
                        sub_resolved = resolved_dir / name
                        if not is_clean and checker is not None:
                            if checker.dir_fully_denied(sub_resolved):
                                continue
                            sub_clean = checker.dir_is_clean_root(sub_resolved)
                        else:
                            sub_clean = True
                        if walk_sorted(sub_dir, sub_resolved, rel_prefix + name + "/", sub_clean):
                            return True
                    else:
                        if req_suffix and not name.endswith(req_suffix):
                            continue
                        if not rx.match(rel_prefix + name):
                            continue
                        candidate = directory / name
                        if checker is not None:
                            try:
                                is_link = entry.is_symlink()
                            except OSError:
                                is_link = True
                            if is_link:
                                if checker.check_path(candidate):
                                    continue
                            elif is_clean:
                                if check_env and _is_secret_name(name.lower()):
                                    continue
                            else:
                                if checker.check_resolved(resolved_dir / name, str(candidate)):
                                    continue
                        matches.append(candidate)
                        if len(matches) >= limit:
                            return True
                return False

            walk_sorted(walk_root, resolved_start, start_prefix, start_clean)
            return "\n".join(map(str, matches)) or "No files matched"

        def fallback_candidates():
            for candidate in base.glob(pattern):
                try:
                    rel_parts = candidate.relative_to(base).parts
                except ValueError:
                    rel_parts = candidate.parts
                if skip_dirs and not skip_dirs.isdisjoint(rel_parts):
                    continue
                if checker is not None and checker.check_path(candidate):
                    continue
                yield candidate

        matches = heapq.nsmallest(500, fallback_candidates())
        return "\n".join(map(str, matches)) or "No files matched"
    except Exception as e:
        return ToolOutcome(f"Error: {e}", "error", "filesystem_error")



