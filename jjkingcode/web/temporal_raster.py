"""Discovery and on-demand GeoTIFF slice materialization for spatial NetCDF (.nc) and HDF5 (.h5/.hdf) grids."""
from __future__ import annotations

import os
from pathlib import Path
import uuid

_Y_NAMES = ("lat", "latitude", "y", "northing", "rlat", "nav_lat", "yc")
_X_NAMES = ("lon", "longitude", "x", "easting", "rlon", "nav_lon", "xc")
_T_NAMES = ("time", "t", "date", "datetime", "step", "band", "times")


def _decode_scalar(val) -> str:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").strip()
    if hasattr(val, "item"):
        try:
            val = val.item()
        except Exception:
            pass
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").strip()
    return str(val).strip()


def _is_monotonic_1d(arr, np) -> bool:
    if arr is None or getattr(arr, "ndim", 0) != 1 or arr.size < 2:
        return False
    vals = np.asarray(arr, dtype=np.float64)
    if not np.all(np.isfinite(vals)):
        return False
    diffs = np.diff(vals)
    return bool(np.all(diffs > 0) or np.all(diffs < 0))


def _format_time_labels(raw_t, attrs: dict, count: int) -> list[str]:
    if count <= 1 and raw_t is None:
        return ["Slice 1"]
    cap = min(count, 500)
    labels: list[str] = []
    if raw_t is not None:
        units = _decode_scalar(attrs.get("units", ""))
        calendar = _decode_scalar(attrs.get("calendar", "standard")) or "standard"
        if "since" in units.lower():
            try:
                import netCDF4
                dates = netCDF4.num2date(raw_t[:cap], units=units, calendar=calendar)
                for d in dates:
                    labels.append(str(d)[:32])
            except Exception:
                labels = []
        if not labels:
            try:
                for v in raw_t[:cap]:
                    labels.append(_decode_scalar(v)[:32])
            except Exception:
                labels = []
    while len(labels) < count:
        labels.append(f"t={len(labels) + 1}")
    return labels[:count]


def _resolve_crs_from_attrs(attrs: dict, x_arr, y_arr) -> str:
    for key in ("crs_wkt", "spatial_ref", "crs", "WKT", "epsg", "EPSG"):
        raw = attrs.get(key)
        if raw is not None:
            text = _decode_scalar(raw)
            if text:
                if text.isdigit():
                    return f"EPSG:{text}"
                return text
    if attrs.get("grid_mapping_name"):
        try:
            from pyproj import CRS
            return CRS.from_cf(attrs).to_wkt()
        except Exception:
            pass
    if x_arr is not None and y_arr is not None:
        xmin, xmax = float(x_arr.min()), float(x_arr.max())
        ymin, ymax = float(y_arr.min()), float(y_arr.max())
        if -90.0 <= ymin <= ymax <= 90.0 and -180.0 <= xmin <= xmax <= 360.0:
            return "EPSG:4326"
        raise ValueError("时空栅格缺少坐标系（CRS）且坐标超出经纬度范围，无法定位")
    return "EPSG:4326"


def _match_axis_role(name: str, units: str, *, axis: str) -> bool:
    low = name.rsplit("/", 1)[-1].casefold()
    u = units.casefold()
    if axis == "y":
        return low in _Y_NAMES or "degrees_north" in u or "latitude" in u
    if axis == "x":
        return low in _X_NAMES or "degrees_east" in u or "longitude" in u
    return low in _T_NAMES or "since" in u


def _discover_netcdf(path: Path, *, want_slice: tuple[str | None, int] | None = None):
    import netCDF4
    import numpy as np

    with netCDF4.Dataset(str(path), mode="r") as ds:
        global_attrs = {k: ds.getncattr(k) for k in ds.ncattrs()}
        candidates: list[dict] = []
        coord_cache: dict[tuple[str, str], np.ndarray | None] = {}

        def _lookup_var(grp, dim_name: str):
            cur = grp
            while cur is not None:
                if dim_name in cur.variables:
                    return cur.variables[dim_name]
                cur = getattr(cur, "parent", None)
            if dim_name in ds.variables:
                return ds.variables[dim_name]
            return None

        def _get_coord_array(grp, prefix: str, dim_name: str):
            key = (prefix, dim_name)
            if key in coord_cache:
                return coord_cache[key]
            cvar = _lookup_var(grp, dim_name)
            arr = None
            if cvar is not None and cvar.ndim == 1:
                vals = np.asarray(cvar[:], dtype=np.float64)
                if 2 <= vals.size <= 32768 and _is_monotonic_1d(vals, np):
                    arr = vals
            coord_cache[key] = arr
            return arr

        def _walk(grp, prefix: str, depth: int):
            if depth > 6:
                return
            for vname, var in grp.variables.items():
                if var.ndim not in (2, 3):
                    continue
                if len(var.dimensions) != var.ndim:
                    continue
                dtype = getattr(var, "dtype", None)
                if dtype is None or not np.issubdtype(dtype, np.number) or np.issubdtype(dtype, np.complexfloating):
                    continue
                full_name = f"{prefix}/{vname}" if prefix else vname
                dims = list(var.dimensions)
                # Ignore 1D coordinate helpers; look at last 2 dims as Y, X (or match names)
                y_dim, x_dim = dims[-2], dims[-1]
                y_arr = _get_coord_array(grp, prefix, y_dim)
                x_arr = _get_coord_array(grp, prefix, x_dim)
                if y_arr is None or x_arr is None:
                    continue

                t_count = 1
                t_labels = ["Static"]
                if var.ndim == 3:
                    t_dim = dims[0]
                    t_count = max(1, int(var.shape[0]))
                    t_var = _lookup_var(grp, t_dim)
                    t_attrs = {k: t_var.getncattr(k) for k in t_var.ncattrs()} if t_var is not None else {}
                    raw_t = t_var[:] if t_var is not None and t_var.ndim == 1 else None
                    t_labels = _format_time_labels(raw_t, t_attrs, t_count)

                v_attrs = {k: var.getncattr(k) for k in var.ncattrs()}
                gm_name = _decode_scalar(v_attrs["grid_mapping"]) if "grid_mapping" in v_attrs else None
                gm_var = _lookup_var(grp, gm_name) if gm_name else None
                crs_attrs = {**global_attrs, **v_attrs}
                if gm_var is not None:
                    crs_attrs.update({k: gm_var.getncattr(k) for k in gm_var.ncattrs()})
                crs_str = _resolve_crs_from_attrs(crs_attrs, x_arr, y_arr)
                unit = _decode_scalar(v_attrs["units"]) if "units" in v_attrs else None
                long_name = _decode_scalar(v_attrs["long_name"]) if "long_name" in v_attrs else None
                candidates.append({
                    "name": full_name,
                    "label": f"{full_name} ({unit})" if unit else full_name,
                    "unit": unit,
                    "description": long_name[:120] if long_name else None,
                    "dims": dims,
                    "shape": [int(s) for s in var.shape],
                    "time_count": t_count,
                    "time_labels": t_labels,
                    "_var": var,
                    "_x": x_arr,
                    "_y": y_arr,
                    "_crs": crs_str,
                })
            for sname, sgrp in grp.groups.items():
                sprefix = f"{prefix}/{sname}" if prefix else sname
                _walk(sgrp, sprefix, depth + 1)

        _walk(ds, "", 0)
        if not candidates:
            return None

        if want_slice is None:
            return {
                "driver": "netCDF",
                "default_variable": candidates[0]["name"],
                "variables": [
                    {k: v for k, v in c.items() if not k.startswith("_")}
                    for c in candidates
                ],
            }

        req_var, time_idx = want_slice
        req_norm = req_var.lstrip("/") if req_var else None
        chosen = next((c for c in candidates if c["name"] == req_norm), None) if req_norm else candidates[0]
        if chosen is None:
            raise ValueError(f"变量 '{req_var}' 在 NetCDF 数据集中不存在或不是空间网格")
        t_count = chosen["time_count"]
        if not (0 <= time_idx < t_count):
            raise ValueError(f"时间片索引 {time_idx} 超出范围 [0, {t_count - 1}]")
        var = chosen["_var"]
        raw = var[time_idx, :, :] if var.ndim == 3 else var[:, :]
        arr = np.ma.array(raw).astype(np.float32).filled(np.nan)
        arr[~np.isfinite(arr)] = np.nan
        return (
            arr,
            chosen["_x"],
            chosen["_y"],
            chosen["_crs"],
            chosen,
            [
                {k: v for k, v in c.items() if not k.startswith("_")}
                for c in candidates
            ],
            "netCDF",
        )


def _discover_hdf5(path: Path, *, want_slice: tuple[str | None, int] | None = None):
    import h5py
    import numpy as np

    with h5py.File(str(path), "r") as hf:
        root_attrs = dict(hf.attrs.items())
        coord_cache: dict[tuple[str, str, int], tuple[np.ndarray | None, dict]] = {}

        def _find_coord(group, length: int, axis: str) -> tuple[np.ndarray | None, dict]:
            cache_key = (group.name, axis, length)
            if cache_key in coord_cache:
                return coord_cache[cache_key]
            names = _Y_NAMES if axis == "y" else (_X_NAMES if axis == "x" else _T_NAMES)
            found: tuple[np.ndarray | None, dict] = (None, {})
            for container in (group, hf):
                for key in container.keys():
                    item = container.get(key)
                    if isinstance(item, h5py.Dataset) and item.ndim == 1 and item.shape[0] == length:
                        units = _decode_scalar(item.attrs.get("units", ""))
                        if key.casefold() in names or _match_axis_role(key, units, axis=axis):
                            vals = np.asarray(item[:])
                            if axis == "t" or _is_monotonic_1d(vals, np):
                                found = (vals, dict(item.attrs.items()))
                                break
                if found[0] is not None:
                    break
            coord_cache[cache_key] = found
            return found

        candidates: list[dict] = []

        def _walk(group):
            for key in group.keys():
                item = group.get(key)
                if isinstance(item, h5py.Group):
                    _walk(item)
                elif isinstance(item, h5py.Dataset):
                    if item.ndim not in (2, 3):
                        continue
                    if not np.issubdtype(item.dtype, np.number) or np.issubdtype(item.dtype, np.complexfloating):
                        continue
                    h, w = int(item.shape[-2]), int(item.shape[-1])
                    if h < 2 or w < 2 or h > 32768 or w > 32768:
                        continue
                    y_arr, _ = _find_coord(group, h, "y")
                    x_arr, _ = _find_coord(group, w, "x")
                    if y_arr is None or x_arr is None:
                        continue
                    y_arr = np.asarray(y_arr, dtype=np.float64)
                    x_arr = np.asarray(x_arr, dtype=np.float64)
                    v_attrs = dict(item.attrs.items())
                    crs_str = _resolve_crs_from_attrs({**root_attrs, **v_attrs}, x_arr, y_arr)
                    unit = _decode_scalar(v_attrs["units"]) if "units" in v_attrs else None
                    long_name = _decode_scalar(v_attrs["long_name"]) if "long_name" in v_attrs else None
                    t_count = 1
                    t_labels = ["Static"]
                    if item.ndim == 3:
                        t_count = max(1, int(item.shape[0]))
                        t_vals, t_attrs = _find_coord(group, t_count, "t")
                        t_labels = _format_time_labels(t_vals, t_attrs, t_count)
                    full_name = item.name.lstrip("/")
                    candidates.append({
                        "name": full_name,
                        "label": f"{full_name} ({unit})" if unit else full_name,
                        "unit": unit,
                        "description": long_name[:120] if long_name else None,
                        "dims": ["time", "y", "x"] if item.ndim == 3 else ["y", "x"],
                        "shape": [int(s) for s in item.shape],
                        "time_count": t_count,
                        "time_labels": t_labels,
                        "_dset": item,
                        "_x": x_arr,
                        "_y": y_arr,
                        "_crs": crs_str,
                    })

        _walk(hf)
        if not candidates:
            return None

        if want_slice is None:
            return {
                "driver": "HDF5",
                "default_variable": candidates[0]["name"],
                "variables": [
                    {k: v for k, v in c.items() if not k.startswith("_")}
                    for c in candidates
                ],
            }

        req_var, time_idx = want_slice
        req_norm = req_var.lstrip("/") if req_var else None
        chosen = next((c for c in candidates if c["name"] == req_norm), None) if req_norm else candidates[0]
        if chosen is None:
            raise ValueError(f"变量 '{req_var}' 在 HDF5 数据集中不存在或不是空间网格")
        t_count = chosen["time_count"]
        if not (0 <= time_idx < t_count):
            raise ValueError(f"时间片索引 {time_idx} 超出范围 [0, {t_count - 1}]")
        dset = chosen["_dset"]
        raw = dset[time_idx, :, :] if dset.ndim == 3 else dset[:, :]
        arr = np.asarray(raw, dtype=np.float64)
        mask = ~np.isfinite(arr)
        for fill_key in ("_FillValue", "missing_value"):
            if fill_key in dset.attrs:
                fv = dset.attrs[fill_key]
                try:
                    fv_num = float(fv.item() if hasattr(fv, "item") else fv[0] if hasattr(fv, "__len__") else fv)
                    if np.isfinite(fv_num):
                        mask |= (arr == fv_num)
                except Exception:
                    pass
        sf = dset.attrs.get("scale_factor", 1.0)
        off = dset.attrs.get("add_offset", 0.0)
        try:
            scale_f = float(sf.item() if hasattr(sf, "item") else sf)
        except Exception:
            scale_f = 1.0
        try:
            offset_f = float(off.item() if hasattr(off, "item") else off)
        except Exception:
            offset_f = 0.0
        if scale_f != 1.0 or offset_f != 0.0:
            arr = arr * scale_f + offset_f
        arr = np.where(mask | ~np.isfinite(arr), np.nan, arr).astype(np.float32)
        return (
            arr,
            chosen["_x"],
            chosen["_y"],
            chosen["_crs"],
            chosen,
            [
                {k: v for k, v in c.items() if not k.startswith("_")}
                for c in candidates
            ],
            "HDF5",
        )


def inspect_temporal_raster(path: Path) -> dict | None:
    """Return spatial variable/time metadata for a .nc/.h5/.hdf file, or None if not spatial."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".nc":
            return _discover_netcdf(path, want_slice=None)
        if suffix in {".h5", ".hdf"}:
            return _discover_hdf5(path, want_slice=None)
    except Exception:
        return None
    return None


def materialize_slice_geotiff(
    path: Path,
    slices_dir: Path,
    token: str,
    *,
    variable: str | None = None,
    time_index: int = 0,
) -> tuple[Path, dict]:
    """Read one 2D variable/time slice and write a north-up float32 GeoTIFF into slices_dir."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds

    suffix = path.suffix.lower()
    if suffix == ".nc":
        loaded = _discover_netcdf(path, want_slice=(variable, time_index))
    elif suffix in {".h5", ".hdf"}:
        loaded = _discover_hdf5(path, want_slice=(variable, time_index))
    else:
        raise ValueError("不支持的时空栅格格式")

    if loaded is None:
        raise ValueError("文件中未检测到具备经纬度/投影坐标的空间网格变量")

    arr, x_coords, y_coords, crs_str, chosen, all_vars, driver_name = loaded
    if y_coords[0] < y_coords[-1]:
        arr = arr[::-1, :]
        y_coords = y_coords[::-1]

    if x_coords[0] > x_coords[-1]:
        arr = arr[:, ::-1]
        x_coords = x_coords[::-1]

    if crs_str.upper() in {"EPSG:4326", "WGS84"} and float(x_coords.max()) > 180.0 and float(x_coords.min()) >= -1e-6:
        wrapped = ((x_coords + 180.0) % 360.0) - 180.0
        order = np.argsort(wrapped)
        sorted_x = wrapped[order]
        diffs = np.diff(sorted_x)
        if diffs.size == 0 or float(diffs.max()) <= float(np.median(diffs)) * 2.5 + 1e-9:
            x_coords = sorted_x
            arr = arr[:, order]
        elif float(x_coords.min()) >= 180.0:
            x_coords = x_coords - 360.0

    h, w = arr.shape
    dx = abs(float(x_coords[-1] - x_coords[0])) / max(1, w - 1)
    dy = abs(float(y_coords[0] - y_coords[-1])) / max(1, h - 1)
    west = float(x_coords.min()) - dx * 0.5
    east = float(x_coords.max()) + dx * 0.5
    south = float(y_coords.min()) - dy * 0.5
    north = float(y_coords.max()) + dy * 0.5
    if crs_str.upper() in {"EPSG:4326", "WGS84"}:
        if float(x_coords.max()) <= 180.0 and float(x_coords.min()) >= -180.0:
            west = max(-180.0, west)
            east = min(180.0, east)
        south = max(-90.0, south)
        north = min(90.0, north)

    slices_dir.mkdir(parents=True, exist_ok=True)
    final_path = slices_dir / f"{token}.slice.tif"
    staging_path = slices_dir / f".{token}.{uuid.uuid4().hex[:8]}.part.tif"
    t_labels = chosen["time_labels"]
    time_label = t_labels[time_index] if time_index < len(t_labels) else f"t={time_index + 1}"

    profile = {
        "driver": "GTiff",
        "width": w,
        "height": h,
        "count": 1,
        "dtype": "float32",
        "crs": crs_str,
        "transform": from_bounds(west, south, east, north, w, h),
        "nodata": np.nan,
        "tiled": True,
        "blockxsize": min(256, max(16, (w + 15) // 16 * 16)),
        "blockysize": min(256, max(16, (h + 15) // 16 * 16)),
        "compress": "DEFLATE",
    }
    try:
        with rasterio.open(staging_path, "w", **profile) as dst:
            dst.write(arr, 1)
            if chosen.get("unit"):
                dst.set_band_description(1, f"{chosen['name']} · {time_label}")
                dst.units = (chosen["unit"],)
            else:
                dst.set_band_description(1, f"{chosen['name']} · {time_label}")
        os.chmod(staging_path, 0o444)
        os.replace(staging_path, final_path)
    except Exception:
        try:
            os.unlink(staging_path)
        except FileNotFoundError:
            pass
        raise

    temporal_meta = {
        "driver": driver_name,
        "variables": all_vars,
        "selected_variable": chosen["name"],
        "time_index": time_index,
        "time_count": chosen["time_count"],
        "time_labels": t_labels,
        "selected_time_label": time_label,
    }
    return final_path, temporal_meta
