"""Bounded, read-only inspection and preview helpers for .nc, .h5, .hdf, and .parquet."""
from __future__ import annotations

from itertools import islice
import io
import json
import math
import os
from pathlib import Path
import tempfile

from jjkingcode.common.media import MediaError
from jjkingcode.tools.registry import ToolOutcome


_DEFAULT_MAX_CHARS = 50_000
_KEY_VAR_ATTRS = (
    "units",
    "long_name",
    "standard_name",
    "_FillValue",
    "missing_value",
    "scale_factor",
    "add_offset",
    "calendar",
)


def _format_attr_value(value, *, max_len: int = 200) -> str:
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    elif hasattr(value, "tolist"):
        try:
            text = repr(value.tolist())
        except Exception:
            text = repr(value)
    else:
        text = repr(value) if not isinstance(value, str) else value
    text = " ".join(text.splitlines())
    if len(text) > max_len:
        return text[:max_len] + "…"
    return text


def _safe_scalar(val):
    if hasattr(val, "item"):
        try:
            val = val.item()
        except Exception:
            pass
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return val


def _summarize_1d_coordinate(var, np) -> str | None:
    try:
        if getattr(var, "ndim", 0) != 1 or not (0 < getattr(var, "size", 0) <= 10_000):
            return None
        arr = np.asarray(var[:])
        if arr.size == 0:
            return None
        if np.issubdtype(arr.dtype, np.number) and not np.issubdtype(arr.dtype, np.complexfloating):
            arr_f = arr.astype(np.float64, copy=False)
            finite = arr_f[np.isfinite(arr_f)]
            if finite.size > 0:
                return f"range=[{float(finite.min()):.6g}, {float(finite.max()):.6g}]"
            return "range=[all non-finite]"
        first_v = _format_attr_value(_safe_scalar(arr[0]), max_len=40)
        last_v = _format_attr_value(_safe_scalar(arr[-1]), max_len=40)
        return f"first={first_v!r}, last={last_v!r}"
    except Exception:
        return None


def inspect_netcdf(path: Path | str, *, max_output_chars: int = _DEFAULT_MAX_CHARS) -> str | ToolOutcome:
    """Inspect NetCDF (.nc) schema, dimensions, global attrs, and 1D coordinate ranges without loading large arrays."""
    p = Path(path)
    if not p.is_file():
        return ToolOutcome(f"Error: file not found: {p}", "error", "file_not_found")
    try:
        import netCDF4
        import numpy as np
    except ImportError:
        return ToolOutcome("NetCDF inspection requires netCDF4 and numpy.", "error", "missing_dependency")

    cap = max(1, int(max_output_chars or _DEFAULT_MAX_CHARS))
    try:
        size_bytes = p.stat().st_size
        with netCDF4.Dataset(str(p), mode="r") as ds:
            lines = [
                f"NetCDF Dataset: {p.name} ({size_bytes:,} bytes, format={ds.file_format})",
            ]
            g_attrs = list(ds.ncattrs())
            if g_attrs:
                lines.append(f"Global Attributes ({len(g_attrs)}):")
                for name in g_attrs[:40]:
                    lines.append(f"  - {name}: {_format_attr_value(ds.getncattr(name))}")
                if len(g_attrs) > 40:
                    lines.append(f"  ... ({len(g_attrs) - 40} more global attributes)")

            var_count = 0
            var_truncated = False

            def _walk_group(grp, prefix: str, depth: int):
                nonlocal var_count, var_truncated
                if depth > 8:
                    lines.append(f"  [Group depth > 8 skipped at {prefix}]")
                    return
                if prefix:
                    lines.append(f"\nGroup: {prefix}")
                dims = list(grp.dimensions.items())
                if dims:
                    dim_parts = [
                        f"{dname}={len(dim)}{' (unlimited)' if dim.isunlimited() else ''}"
                        for dname, dim in dims[:100]
                    ]
                    if len(dims) > 100:
                        dim_parts.append(f"... (+{len(dims) - 100} more)")
                    lines.append("Dimensions: " + ", ".join(dim_parts))

                if grp.variables:
                    lines.append("Variables:")
                for vname, var in grp.variables.items():
                    if var_count >= 100:
                        var_truncated = True
                        break
                    var_count += 1
                    full_name = f"{prefix}/{vname}" if prefix else vname
                    dims_str = ", ".join(var.dimensions)
                    lines.append(
                        f"  - {full_name} ({dims_str}): shape={tuple(var.shape)}, dtype={var.dtype}"
                    )
                    attr_notes = []
                    var_attrs = set(var.ncattrs())
                    for key in _KEY_VAR_ATTRS:
                        if key in var_attrs:
                            attr_notes.append(f"{key}={_format_attr_value(var.getncattr(key), max_len=80)}")
                    coord_summary = _summarize_1d_coordinate(var, np)
                    if coord_summary:
                        attr_notes.append(coord_summary)
                    if attr_notes:
                        lines.append(f"      {'; '.join(attr_notes)}")

                if not var_truncated:
                    for subname, subgrp in grp.groups.items():
                        sub_prefix = f"{prefix}/{subname}" if prefix else f"/{subname}"
                        _walk_group(subgrp, sub_prefix, depth + 1)

            _walk_group(ds, "", 0)
            if var_truncated:
                lines.append("... (variable listing truncated at 100 variables)")
        return "\n".join(lines)[:cap]
    except Exception as exc:
        return ToolOutcome(
            f"Error reading NetCDF {p.name}: {type(exc).__name__}: {exc}",
            "error",
            "netcdf_read_error",
        )


def _inspect_legacy_hdf_via_rasterio(p: Path) -> str | None:
    try:
        import rasterio
        with rasterio.open(str(p)) as src:
            lines = [
                f"HDF Raster (via GDAL/{src.driver}): {p.name} ({p.stat().st_size:,} bytes)",
                f"Dimensions: {src.width} x {src.height} px | Bands: {src.count} | CRS: {src.crs or 'Unspecified'}",
            ]
            subs = src.subdatasets
            if subs:
                lines.append(f"Subdatasets ({len(subs)}):")
                for s in subs[:20]:
                    lines.append(f"  - {s}")
                if len(subs) > 20:
                    lines.append(f"  ... ({len(subs) - 20} more subdatasets)")
            return "\n".join(lines)
    except Exception:
        return None


def inspect_hdf5(path: Path | str, *, max_output_chars: int = _DEFAULT_MAX_CHARS) -> str | ToolOutcome:
    """Inspect HDF5 (.h5/.hdf) hierarchy, dataset metadata, and small-array previews safely."""
    p = Path(path)
    if not p.is_file():
        return ToolOutcome(f"Error: file not found: {p}", "error", "file_not_found")
    try:
        import h5py
        import numpy as np
    except ImportError:
        return ToolOutcome("HDF5 inspection requires h5py and numpy.", "error", "missing_dependency")

    cap = max(1, int(max_output_chars or _DEFAULT_MAX_CHARS))
    try:
        size_bytes = p.stat().st_size
        with h5py.File(str(p), "r") as hf:
            lines = [f"HDF5 Dataset: {p.name} ({size_bytes:,} bytes)"]
            root_attrs = list(hf.attrs.items())
            if root_attrs:
                lines.append(f"Root Attributes ({len(root_attrs)}):")
                for k, v in root_attrs[:40]:
                    lines.append(f"  - {k}: {_format_attr_value(v)}")
                if len(root_attrs) > 40:
                    lines.append(f"  ... ({len(root_attrs) - 40} more root attributes)")

            node_count = 0
            truncated = False

            def _walk(group, depth: int):
                nonlocal node_count, truncated
                if depth > 8:
                    return
                for name in group.keys():
                    if node_count >= 200:
                        truncated = True
                        return
                    node_count += 1
                    item = group.get(name)
                    if isinstance(item, h5py.Group):
                        attr_str = ", ".join(
                            f"{ak}={_format_attr_value(av, max_len=60)}"
                            for ak, av in islice(item.attrs.items(), 10)
                        )
                        extra = f" | attrs: {attr_str}" if attr_str else ""
                        lines.append(f"  [Group] {item.name} ({len(item)} children){extra}")
                        _walk(item, depth + 1)
                    elif isinstance(item, h5py.Dataset):
                        meta_parts = [f"shape={tuple(item.shape)}", f"dtype={item.dtype}", f"size={item.size:,}"]
                        if item.chunks:
                            meta_parts.append(f"chunks={item.chunks}")
                        if item.compression:
                            meta_parts.append(f"compression={item.compression}")
                        lines.append(f"  [Dataset] {item.name}: {', '.join(meta_parts)}")
                        if item.attrs:
                            attr_str = "; ".join(
                                f"{ak}={_format_attr_value(av, max_len=60)}"
                                for ak, av in islice(item.attrs.items(), 10)
                            )
                            lines.append(f"      attrs: {attr_str}")
                        if 0 < item.size <= 1000:
                            try:
                                arr = np.asarray(item[()])
                                if np.issubdtype(arr.dtype, np.number) and not np.issubdtype(arr.dtype, np.complexfloating):
                                    arr_f = arr.astype(np.float64, copy=False)
                                    fin = arr_f[np.isfinite(arr_f)]
                                    if fin.size > 0:
                                        lines.append(
                                            f"      stats: min={float(fin.min()):.6g}, max={float(fin.max()):.6g}, mean={float(fin.mean()):.6g}"
                                        )
                                flat = arr.reshape(-1)[:8]
                                sample_items = [_format_attr_value(_safe_scalar(v), max_len=40) for v in flat]
                                lines.append(f"      sample: [{', '.join(sample_items)}{', ...' if item.size > 8 else ''}]")
                            except Exception:
                                pass

            lines.append("Hierarchy:")
            _walk(hf, 0)
            if node_count == 0:
                lines.append("  (empty root group)")
            if truncated:
                lines.append("... (hierarchy truncated at 200 nodes)")
        return "\n".join(lines)[:cap]
    except Exception as exc:
        if p.suffix.lower() == ".hdf":
            fallback = _inspect_legacy_hdf_via_rasterio(p)
            if fallback is not None:
                return fallback[:cap]
            return ToolOutcome(
                f"Error reading HDF file {p.name}: h5py failed ({exc}). Legacy HDF4 files require GDAL HDF4 driver or conversion to NetCDF/HDF5.",
                "error",
                "hdf_read_error",
            )
        return ToolOutcome(f"Error reading HDF5 {p.name}: {type(exc).__name__}: {exc}", "error", "hdf_read_error")


def _cell_to_str(val, *, max_len: int = 200) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        text = val.decode("utf-8", errors="replace")
    else:
        text = str(val)
    if len(text) > max_len:
        return text[:max_len] + "…"
    return text


def inspect_parquet(
    path: Path | str,
    *,
    max_rows: int = 25,
    mode: str = "auto",
    max_col_width: int = 200,
    max_output_chars: int = _DEFAULT_MAX_CHARS,
) -> str | ToolOutcome:
    """Inspect Parquet schema from footer and stream a bounded preview without loading full file."""
    p = Path(path)
    if not p.is_file():
        return ToolOutcome(f"Error: file not found: {p}", "error", "file_not_found")
    try:
        import pyarrow.parquet as pq
    except ImportError:
        return ToolOutcome("Parquet inspection requires pyarrow.", "error", "missing_dependency")

    cap = max(1, int(max_output_chars or _DEFAULT_MAX_CHARS))
    limit = max(1, min(int(max_rows or 25), 500))
    col_w = max(8, min(int(max_col_width or 200), 500))
    try:
        size_bytes = p.stat().st_size
        pf = pq.ParquetFile(str(p))
        meta = pf.metadata
        schema = pf.schema_arrow
        lines = [
            f"Parquet Dataset: {p.name} ({size_bytes:,} bytes)",
            f"Rows: {meta.num_rows:,} | Row groups: {meta.num_row_groups} | Columns: {meta.num_columns}",
            "Schema:",
        ]
        rg0 = meta.row_group(0) if meta.num_row_groups > 0 else None
        for idx, field in enumerate(islice(schema, 100)):
            stat_str = ""
            if rg0 is not None and idx < rg0.num_columns:
                col_meta = rg0.column(idx)
                if col_meta.is_stats_set and col_meta.statistics is not None:
                    st = col_meta.statistics
                    parts = []
                    if getattr(st, "has_min_max", False):
                        parts.append(f"rg0_min={_cell_to_str(st.min, max_len=40)}")
                        parts.append(f"rg0_max={_cell_to_str(st.max, max_len=40)}")
                    if getattr(st, "has_null_count", False):
                        parts.append(f"rg0_nulls={st.null_count}")
                    if parts:
                        stat_str = f" ({', '.join(parts)})"
            lines.append(f"  - {field.name}: {field.type}{stat_str}")
        if len(schema) > 100:
            lines.append(f"  ... ({len(schema) - 100} more columns)")

        if mode != "summary" and meta.num_rows > 0:
            shown_rows: list[list[str]] = []
            col_names = [f.name for f in islice(schema, 32)]
            for batch in pf.iter_batches(batch_size=min(limit, 256), columns=col_names):
                py_cols = [batch.column(i).to_pylist() for i in range(len(col_names))]
                for r_idx in range(batch.num_rows):
                    shown_rows.append([_cell_to_str(py_cols[c][r_idx], max_len=col_w) for c in range(len(col_names))])
                    if len(shown_rows) >= limit:
                        break
                if len(shown_rows) >= limit:
                    break

            lines.append(f"\nPreview (first {len(shown_rows)} of {meta.num_rows:,} rows):")
            widths = [
                min(max([len(c), *(len(r[i]) for r in shown_rows[:50])]), col_w)
                for i, c in enumerate(col_names)
            ]
            header_line = " | ".join(col_names[i].ljust(widths[i]) for i in range(len(col_names)))
            sep_line = "-+-".join("-" * max(1, widths[i]) for i in range(len(col_names)))
            lines.append(header_line)
            lines.append(sep_line)
            for r in shown_rows:
                lines.append(" | ".join(r[i].ljust(widths[i]) for i in range(len(col_names))))
            if len(schema) > 32:
                lines.append(f"... ({len(schema) - 32} additional columns omitted in preview table)")

        out = "\n".join(lines)
        if len(out) > cap:
            out = out[:cap] + "\n... [output truncated to protect context window]"
        return out
    except Exception as exc:
        return ToolOutcome(f"Error reading Parquet {p.name}: {type(exc).__name__}: {exc}", "error", "parquet_read_error")


def preview_parquet_table(
    data: bytes | None = None,
    *,
    file_path: Path | str | None = None,
    max_rows: int = 200,
    max_cols: int = 32,
) -> dict:
    """Build a bounded TablePreview payload for a .parquet file or buffer."""
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise MediaError("Parquet 预览依赖 pyarrow 未安装", code="table_not_ready", status=503) from exc

    source = str(file_path) if file_path is not None else io.BytesIO(data or b"")
    try:
        pf = pq.ParquetFile(source)
        meta = pf.metadata
        schema = pf.schema_arrow
        col_names = [f.name for f in islice(schema, max_cols)]
        truncated = len(schema) > max_cols or meta.num_rows > max_rows
        rows: list[list[str]] = []
        payload_bytes = 0
        if col_names and meta.num_rows > 0:
            for batch in pf.iter_batches(batch_size=min(max_rows, 200), columns=col_names):
                py_cols = [batch.column(i).to_pylist() for i in range(len(col_names))]
                for r_idx in range(batch.num_rows):
                    if len(rows) >= max_rows:
                        truncated = True
                        break
                    row_vals: list[str] = []
                    for c_idx in range(len(col_names)):
                        raw_v = py_cols[c_idx][r_idx]
                        if isinstance(raw_v, float) and not math.isfinite(raw_v):
                            text = str(raw_v)
                        elif isinstance(raw_v, bytes):
                            text = raw_v.decode("utf-8", errors="replace")
                        elif raw_v is None:
                            text = ""
                        else:
                            text = str(raw_v)
                        if len(text) > 1000:
                            truncated = True
                            text = text[:1000]
                        row_vals.append(text)
                    payload_bytes += len(json.dumps(row_vals, ensure_ascii=False).encode("utf-8"))
                    if payload_bytes > 256 * 1024:
                        truncated = True
                        break
                    rows.append(row_vals)
                if len(rows) >= max_rows or payload_bytes > 256 * 1024:
                    break
        return {
            "kind": "table",
            "columns": col_names,
            "rows": rows,
            "truncated": truncated,
        }
    except MediaError:
        raise
    except Exception as exc:
        raise MediaError(f"Parquet 文件无法解析: {type(exc).__name__}", code="invalid_table", status=422) from exc


def preview_scientific_bytes(filename: str, data: bytes) -> dict:
    """Render bounded metadata text preview for .nc, .h5, or .hdf bytes."""
    suffix = Path(filename).suffix.lower()
    fd, tmp_name = tempfile.mkstemp(prefix="jj_sci_", suffix=suffix)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(data)
        result = inspect_netcdf(tmp_path) if suffix == ".nc" else inspect_hdf5(tmp_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    if isinstance(result, ToolOutcome):
        raise MediaError(str(result), code="invalid_scientific_file", status=422)
    encoded = result.encode("utf-8")
    return {
        "kind": "text",
        "text": encoded[:256 * 1024].decode("utf-8", errors="ignore"),
        "truncated": len(encoded) > 256 * 1024,
    }
