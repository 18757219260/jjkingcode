"""Conservative raster inspection and reproducible previews, without session state.

File positions are never interpreted as sensor band numbers. Heavy dependencies
are lazy. Product decoding, external masks, registration and reprojection belong
to explicit preprocessing, not this single-dataset preview module.
"""
from __future__ import annotations

import io
import math
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jjkingcode.common.raster_display import (
    alpha_policy, band_labels, calibrate, continuous_rgb, display_inputs, read_raw_band, rgba_with_mask,
)


RASTER_OPTIONS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "description": (
        "Raster display recipe. Auto uses explicit RGB metadata, otherwise a labeled single-band "
        "preview; never guesses sensor band order or NDVI. Inspect metadata first."
    ),
    "properties": {
        "view": {"type": "string", "enum": ["auto", "metadata", "rgb", "gray", "index", "categorical"]},
        "bands": {
            "type": "array", "minItems": 1, "maxItems": 3,
            "items": {"oneOf": [{"type": "integer", "minimum": 1}, {"type": "string"}]},
            "description": "One band, or three bands in R,G,B order. Use 1-based FILE positions or exact unique descriptions/common_name/band_name. Sensor band labels (e.g. B04, Red) are not necessarily file band positions.",
        },
        "range": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                  "description": "Fixed shared [low, high] AFTER calibration/transform. Required for index; reuse across dates."},
        "percentiles": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                        "description": "Robust display bounds, default [2,98]; not cloud removal. Mutually exclusive with range."},
        "stretch": {"type": "string", "enum": ["shared", "per_channel"],
                    "description": "RGB percentile mode: 'shared' (default, preserves inter-band ratio) or 'per_channel' (independent per channel for false-color or imbalanced scenes). Mutually exclusive with range."},
        "gamma": {"type": "number", "exclusiveMinimum": 0,
                  "description": "Display output = normalized ** (1/gamma), default 1. Not for categorical data."},
        "calibration": {"type": "string", "enum": ["metadata", "none"],
                        "description": "Apply stored scale/offset (default), or explicitly use raw values. Missing calibration is not inferred."},
        "transform": {"type": "string", "enum": ["linear", "power_db", "amplitude_db"],
                      "description": "Single-band only for dB: 10*log10(power) or 20*log10(amplitude); nonpositive values masked. Already-dB data uses linear."},
        "mask": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "band": {"type": "integer", "minimum": 1},
                "valid_values": {"type": "array", "minItems": 1, "maxItems": 256, "items": {"type": "number"}},
            },
            "required": ["band", "valid_values"],
            "description": "Optional same-grid quality band in THIS file, with explicit valid raw values. No QA-bit decoding or external-mask alignment.",
        },
    },
}

_MAX_PIXELS = 1_000_000
_MAX_BANDS = 64
_SOURCE_READ_BYTES = 256 * 1024 * 1024
_SOURCE_READ_BLOCKS = 4096
_SPARSE_MAX_WINDOWS = 256
_SPARSE_READ_BYTES = 128 * 1024 * 1024
_MAX_WINDOW_BLOCK_BYTES = 4 * 1024 * 1024
_QUALITY_LABELS = frozenset({
    "scl", "qa", "qc", "quality", "mask", "classification", "class", "landcover",
    "land cover", "flag", "validity", "scene classification", "scene classification layer",
})


@dataclass
class RasterInspection:
    report: str
    png: bytes | None = None
    recipe: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _options(options):
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ValueError("raster must be an object")
    unknown = set(options) - set(RASTER_OPTIONS_SCHEMA["properties"])
    if unknown:
        raise ValueError(f"unknown raster option(s): {', '.join(sorted(unknown))}")
    out = {"view": "auto", "gamma": 1.0, "calibration": "metadata", "transform": "linear", "stretch": "shared", **options}
    for key in ("view", "calibration", "transform", "stretch"):
        if out[key] not in RASTER_OPTIONS_SCHEMA["properties"][key]["enum"]:
            raise ValueError(f"invalid raster.{key}: {out[key]!r}")
    if not _number(out["gamma"]) or out["gamma"] <= 0:
        raise ValueError("raster.gamma must be a finite positive number")
    if "range" in out and "percentiles" in out:
        raise ValueError("choose raster.range OR raster.percentiles")
    if "range" in out and out["stretch"] == "per_channel":
        raise ValueError("choose raster.range OR raster.stretch='per_channel'")
    for key in ("range", "percentiles"):
        if key not in out:
            continue
        values = out[key]
        if not isinstance(values, (list, tuple)) or len(values) != 2 or not all(_number(v) for v in values) or values[0] >= values[1]:
            raise ValueError(f"raster.{key} must be two finite increasing numbers")
        if key == "percentiles" and not (0 <= values[0] < values[1] <= 100):
            raise ValueError("raster.percentiles must be within [0,100]")
    if "bands" in out:
        bands = out["bands"]
        if not isinstance(bands, (list, tuple)) or len(bands) not in (1, 3):
            raise ValueError("raster.bands must contain one band or three RGB bands")
        if any(not ((type(b) is int and b >= 1) or (isinstance(b, str) and b.strip())) for b in bands):
            raise ValueError("bands must be positive 1-based file indexes or nonempty names")
    if "mask" in out:
        mask = out["mask"]
        if not isinstance(mask, dict) or set(mask) != {"band", "valid_values"}:
            raise ValueError("raster.mask requires only band and valid_values")
        if type(mask["band"]) is not int or mask["band"] < 1:
            raise ValueError("mask.band must be a positive file index")
        values = mask["valid_values"]
        if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 256 or not all(_number(v) for v in values):
            raise ValueError("mask.valid_values requires 1-256 finite raw values")
    if out["view"] == "index" and "range" not in out:
        raise ValueError("index requires an explicit fixed raster.range; no index identity/range is guessed")
    if out["view"] == "metadata" and set(options) != {"view"}:
        raise ValueError("metadata view accepts no display options")
    return out


def _shape(width, height, pixels, side=1024):
    scale = min(1.0, side / max(width, height), (pixels / (width * height)) ** 0.5)
    w, h = max(1, int(width * scale)), max(1, int(height * scale))
    # Very elongated rasters can exceed the area budget after clamping to 1.
    if w * h > pixels:
        if w >= h:
            w = max(1, pixels // h)
        else:
            h = max(1, pixels // w)
    return h, w


def _band_info(src, indexes):
    result = {}
    for i in indexes:
        labels = band_labels(src, i)
        result[i] = {
            **labels,
            "description": labels["description"] or "unspecified",
            "color": src.colorinterp[i - 1].name,
            "scale": src.scales[i - 1], "offset": src.offsets[i - 1],
            "unit": src.units[i - 1] or "unspecified",
        }
    return result


def _select(src, info, opts, warnings):
    if "bands" in opts:
        selected = []
        for band in opts["bands"]:
            if isinstance(band, str):
                matches = [i for i, meta in info.items() if band.strip().casefold() in meta["names"]]
                if len(matches) != 1:
                    raise ValueError(f"band name {band!r} is missing or ambiguous; use an explicit file index")
                band = matches[0]
            if band > src.count:
                raise ValueError(f"file band {band} exceeds band count {src.count}")
            selected.append(band)
        source = "explicit file band mapping"
    else:
        selected = []
        source = "unknown"
        if opts["view"] in ("auto", "rgb"):
            mappings = []
            for field in ("color", "names"):
                mapping = []
                for color in ("red", "green", "blue"):
                    hits = [i for i, meta in info.items() if (meta[field] == color if field == "color" else color in meta[field])]
                    if len(hits) != 1:
                        break
                    mapping.append(hits[0])
                if len(mapping) == 3 and len(set(mapping)) == 3:
                    if field == "color" and any(info[i]["spectral_label"] for i in mapping):
                        warnings.append("RGB color interpretation coexists with spectral band labels; it may be a writer default. Specify raster.bands to confirm the mapping.")
                    else:
                        mappings.append(mapping)
            if mappings and all(m == mappings[0] for m in mappings):
                selected, source = mappings[0], "declared RGB metadata (not a sensor-order assumption)"
            elif mappings:
                warnings.append("Conflicting RGB metadata; specify raster.bands explicitly.")
        if not selected:
            if opts["view"] == "rgb":
                raise ValueError("RGB requires three explicit bands or unambiguous RGB metadata")
            if opts["view"] != "auto" and src.count > 1:
                raise ValueError("select one raster.bands entry for this multiband file")
            selected = [1]
            source = ("fallback file band 1; physical meaning unconfirmed" if opts["view"] == "auto"
                      else "single file band selected by explicit view")
    view = opts["view"]
    if view == "auto":
        view = "rgb" if len(selected) == 3 else ("categorical" if info[selected[0]]["color"] == "palette" else "gray")
    if (view == "rgb" and len(selected) != 3) or (view != "rgb" and len(selected) != 1):
        raise ValueError("RGB needs three bands; gray/index/categorical needs one")
    if len(set(selected)) != len(selected):
        raise ValueError("RGB bands must be distinct")
    if view == "rgb" and opts["transform"] != "linear":
        raise ValueError("dB transforms require a single band")
    if view != "rgb" and opts["stretch"] == "per_channel":
        raise ValueError("per_channel stretch requires RGB view")
    if source.startswith("fallback") and view != "categorical":
        warnings.append("Unknown band semantics: single-band grayscale only; no RGB, NDVI or agricultural interpretation inferred.")
    return selected, view, source


def _block_decode_bytes(src, index):
    import numpy as np

    def itemsize(dtype):
        try:
            return np.dtype(dtype).itemsize
        except TypeError:
            return 16

    # A window on a pixel-interleaved TIFF may decode every band of a block.
    band_separate = getattr(src.interleaving, "value", None) == "band"
    sizes = [itemsize(dtype) for dtype in src.dtypes]
    data_size = sizes[index - 1] if band_separate else sum(sizes)
    flags = {flag.name for flag in src.mask_flag_enums[index - 1]}
    mask_size = max(sizes) if "alpha" in flags else int("all_valid" not in flags)
    height, width = src.block_shapes[index - 1]
    return height * width * (data_size + mask_size)


def _full_read_within_budget(src, indexes, *, passes):
    blocks = decoded = 0
    for i in indexes:
        bh, bw = src.block_shapes[i - 1]
        count = ((src.height + bh - 1) // bh) * ((src.width + bw - 1) // bw) * passes
        blocks += count
        decoded += count * _block_decode_bytes(src, i)
        if blocks > _SOURCE_READ_BLOCKS or decoded > _SOURCE_READ_BYTES:
            return False
    return True


def _inspection_grid(src, indexes, passes, path, stack):
    """Only claim overview I/O savings when opening and using that layer explicitly."""
    if _full_read_within_budget(src, indexes, passes=passes):
        return src, None
    if src.driver == "GTiff":
        import rasterio
        levels = [src.overviews(i) for i in indexes]
        for level, factor in enumerate(levels[0]):
            if factor <= 1 or any(level >= len(b) or b[level] != factor for b in levels):
                continue
            with ExitStack() as candidate_stack:
                try:
                    candidate = candidate_stack.enter_context(rasterio.open(path, overview_level=level))
                except rasterio.errors.RasterioIOError:
                    continue
                if (candidate.count == src.count and
                        (candidate.width < src.width or candidate.height < src.height) and
                        _full_read_within_budget(candidate, indexes, passes=passes)):
                    stack.enter_context(candidate_stack.pop_all())
                    return candidate, factor
    return None, None


def _read_band(src, index, shape, *, ignore_alpha=False):
    from rasterio.enums import Resampling
    return read_raw_band(src, index, ignore_alpha=ignore_alpha, out_shape=shape, resampling=Resampling.nearest)


def _scanline_grid(src, indexes, selected, mask, pixels):
    """Plan one shared full-extent grid using only individually budgeted TIFF rows."""
    if src.driver != "GTiff" or any(src.block_shapes[i - 1] != (1, src.width) for i in indexes):
        return None
    # This path uses the same modest grid for the preview and its statistics.
    reads = {i for i in indexes if "complex" not in src.dtypes[i - 1]}
    mask_flags = src.mask_flag_enums
    extra = set()
    if selected:
        _, stats_ignore, _ = alpha_policy(src, ())
        _, display_ignore, _ = alpha_policy(src, selected)
        if stats_ignore != display_ignore:
            # Explicitly displaying alpha can change the validity mask on RGB/QA.
            extra = {i for i in [*selected, mask] if i in reads
                     and any(flag.name == "alpha" for flag in mask_flags[i - 1])}
    shape = _shape(src.width, src.height, min(pixels, 65_536), side=256)
    costs = [_block_decode_bytes(src, i) for i in sorted(reads) + sorted(extra)]
    if (costs and max(costs) <= _MAX_WINDOW_BLOCK_BYTES
            and len(costs) * shape[0] <= _SOURCE_READ_BLOCKS
            and sum(costs) * shape[0] <= _SOURCE_READ_BYTES):
        return shape
    return None


def _read_scanlines(src, index, shape, *, ignore_alpha=False):
    import numpy as np
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    rows, cols = shape
    data = np.empty(shape, dtype=np.float64)
    for row in range(rows):
        native_row = (2 * row + 1) * src.height // (2 * rows)
        data[row, :] = read_raw_band(src, index, ignore_alpha=ignore_alpha,
                                     window=Window(0, native_row, src.width, 1),
                                     out_shape=(1, cols), resampling=Resampling.nearest)[0]
    return data


def _band_line(src, i, meta):
    label = str(meta["description"])[:100]
    return (f"- Band {i} ({src.dtypes[i-1]}): description={label!r}, color={meta['color']}, "
            f"unit={str(meta['unit'])[:60]!r}, scale={meta['scale']:.8g}, offset={meta['offset']:.8g}, "
            f"nodata={src.nodatavals[i-1]!r}")


def _stat_line(band):
    import numpy as np

    valid = band[np.isfinite(band)]
    if not valid.size:
        return "  100.0% NoData/nonfinite in this sample"
    p2, p50, p98 = np.percentile(valid, [2, 50, 98])
    return f"  min={valid.min():.6g}, max={valid.max():.6g}, mean={valid.mean():.6g}, std={valid.std():.6g}, invalid={100*(1-valid.size/band.size):.1f}% | P2={p2:.6g}, P50={p50:.6g}, P98={p98:.6g}"


def _statistics(src, info, pixels, *, read=None):
    read = read or _read_band
    shape = _shape(src.width, src.height, min(pixels, 65_536), side=256)
    lines = [f"\nBand Statistics: raw values; nearest-neighbor sample {shape[1]} x {shape[0]}; not full-resolution statistics; no display/quality-mask filtering."]
    _, ignore_alpha, _ = alpha_policy(src, ())
    for i, meta in info.items():
        lines.append(_band_line(src, i, meta))
        if "complex" in src.dtypes[i-1]:
            lines.append("  Complex values: scalar statistics skipped; choose amplitude/phase explicitly.")
        else:
            lines.append(_stat_line(read(src, i, shape, ignore_alpha=ignore_alpha)))
    return lines


def _sparse_statistics(src, info):
    import numpy as np
    from rasterio.windows import Window

    indexes = [i for i in info if "complex" not in src.dtypes[i - 1]]
    costs = [_block_decode_bytes(src, i) for i in indexes]
    count = 0
    if costs and max(costs) <= _MAX_WINDOW_BLOCK_BYTES:
        count = min(_SPARSE_MAX_WINDOWS // len(costs), _SPARSE_READ_BYTES // sum(costs))
    if not count:
        return ["\nSource Band Metadata (no pixel sampling; source-block budget exceeded):",
                *(_band_line(src, i, meta) for i, meta in info.items())], 0, 0
    ny = min(src.height, 16, math.isqrt(count))
    nx = min(src.width, 16, count // ny)
    windows = [Window((2*x+1) * src.width // (2*nx), (2*y+1) * src.height // (2*ny), 1, 1)
               for y in range(ny) for x in range(nx)]
    lines = [f"\nBand Statistics: sparse block-grid sample ({nx} x {ny} single-pixel windows per band); not full-raster statistics; no display/quality-mask filtering."]
    _, ignore_alpha, _ = alpha_policy(src, ())
    for i, meta in info.items():
        lines.append(_band_line(src, i, meta))
        if i not in indexes:
            lines.append("  Complex values: scalar statistics skipped; choose amplitude/phase explicitly.")
            continue
        samples = np.fromiter((read_raw_band(src, i, window=w, ignore_alpha=ignore_alpha).item()
                               for w in windows), dtype=np.float64, count=len(windows))
        lines.append(_stat_line(samples))
    return lines, len(windows), len(windows) * len(indexes)


def _render(src, info, opts, shape, warnings, *, read=None):
    import numpy as np
    from PIL import Image

    read = read or _read_band
    selected, view, source = _select(src, info, opts, warnings)
    mask = opts.get("mask")
    implicit_scalar = source.startswith("fallback")
    declared_opacity = alpha_policy(src, ())[0]
    auxiliary = {declared_opacity} if declared_opacity is not None else set()
    if mask:
        auxiliary.add(mask["band"])
    cached_aux = {}

    def read_preview(index, *, ignore_alpha=False):
        key = (index, ignore_alpha)
        if key in cached_aux:
            return cached_aux[key]
        band = read(src, index, shape, ignore_alpha=ignore_alpha)
        if index in auxiliary and len(cached_aux) < 3:
            cached_aux[key] = band
        return band

    def prepare(bands, display_view):
        raw, valid, alpha, alpha_band, conflict = display_inputs(src, bands, read_preview, mask=mask)
        quality_hint = (implicit_scalar and opts["transform"] == "linear" and
                        bool(info[bands[0]]["names"] & _QUALITY_LABELS))
        calibration_mode = "none" if quality_hint else opts["calibration"]
        if display_view == "categorical":
            data, coefficients = None, None
        else:
            data, coefficients = calibrate(src, bands, raw, valid,
                                          calibration=calibration_mode, transform=opts["transform"])
        return raw, valid, alpha, alpha_band, conflict, data, coefficients, quality_hint, calibration_mode

    state = prepare(selected, view)
    if implicit_scalar and not state[1].any():
        first = selected[0]
        for index, meta in info.items():
            if index == first or index in auxiliary or "complex" in src.dtypes[index - 1]:
                continue
            candidate_view = "categorical" if meta["color"] == "palette" else "gray"
            candidate = prepare([index], candidate_view)
            if candidate[1].any():
                selected, view, state = [index], candidate_view, candidate
                source = f"automatic file band {index}; band {first} has no valid pixels in the preview sample"
                warnings.append(f"Band {first} has no valid pixels on the preview grid after masking; preview uses band {index}. No sensor band mapping inferred.")
                break
    raw, valid, alpha, alpha_band, conflict, data, calibration, quality_hint, calibration_mode = state
    if conflict:
        warnings.append("Alpha interpretation conflicts with a spectral band label; that band is not used as display opacity.")
    screening = (f"explicit raw-value mask: band {mask['band']}, valid_values={mask['valid_values']}; meaning supplied by caller"
                 if mask else "not applied; no product-specific cloud/shadow/saturation rules inferred")
    recipe = {
        "view": view, "bands": selected, "mapping_source": source,
        "descriptions": [info[i]["description"] for i in selected],
        "sample_shape": list(shape), "resampling": "nearest",
        "quality_screening": screening, "alpha_band": alpha_band,
    }
    if quality_hint:
        recipe["band_role"] = "classification_or_quality"
        warnings.append("The source label indicates a classification or quality band; displayed values are raw codes, not reflectance, natural color, or inferred class names.")
    if view == "categorical":
        if any(k in opts for k in ("range", "percentiles")) or opts["gamma"] != 1 or opts["transform"] != "linear":
            raise ValueError("categorical data cannot be stretched, gamma-corrected or log-transformed")
        try:
            palette = src.colormap(selected[0])
        except ValueError:
            raise ValueError("categorical preview needs an existing color table; no arbitrary category colors are invented") from None
        rgb = np.zeros((*shape, 3), dtype=np.uint8)
        mapped = np.zeros(shape, dtype=bool)
        legend = []
        values, inverse = np.unique(raw[0][valid], return_inverse=True)
        colors = np.zeros((values.size, 4), dtype=np.uint8)
        known = np.zeros(values.size, dtype=bool)
        for position, value in enumerate(values):
            if value != int(value) or int(value) not in palette:
                continue
            color = palette[int(value)]
            colors[position, :3] = color[:3]
            colors[position, 3] = color[3] if len(color) == 4 else 255
            known[position] = True
            if len(legend) < 32:
                legend.append({"value": int(value), "rgba": list(color)})
        rgb[valid] = colors[inverse, :3]
        alpha[valid] = np.minimum(alpha[valid], colors[inverse, 3])
        mapped[valid] = known[inverse]
        if np.any(valid & ~mapped):
            warnings.append("Categories absent from the source color table are transparent, not interpolated.")
        valid &= mapped
        recipe.update(calibration="raw category codes (scale/offset not applied)", stretch="source color table", legend=legend)
        warnings.append("Category legend lists up to 32 sampled codes; class names/meaning are not inferred. Source colors are preserved, not accessibility-validated.")
    else:
        if opts["transform"] != "linear":
            warnings.append("dB conversion requested explicitly; nonpositive values are masked. Already-dB inputs must use transform=linear.")
        if not valid.any():
            raise ValueError("no valid pixels remain after masks/calibration/transform")
        native = (view == "rgb" and
                  opts["stretch"] != "per_channel" and
                  all(src.dtypes[i-1] == "uint8" for i in selected) and
                  all(c["scale"] == 1 and c["offset"] == 0 for c in calibration) and
                  not any(k in opts for k in ("range", "percentiles")) and opts["gamma"] == 1)
        if native:
            low, high, stretch = 0.0, 255.0, "native uint8 RGB (no stretch)"
            rgb = continuous_rgb(data, (low, high), opts["gamma"])
            if opts["transform"] == "linear" and high > low and max(selected + ([mask["band"]] if mask else [])) <= 64:
                recipe["map_rendering"] = {"mode": "fixed", "bands": selected, "range": [float(low), float(high)],
                                           "gamma": opts["gamma"], "calibration": calibration_mode}
                if mask:
                    recipe["map_rendering"]["mask"] = mask
            recipe.update(calibration=calibration, transform=opts["transform"], range=[float(low), float(high)],
                          stretch=stretch, gamma=opts["gamma"], units=[info[i]["unit"] for i in selected])
        elif "range" not in opts and view == "rgb" and opts["stretch"] == "per_channel":
            percentiles = opts.get("percentiles", [2, 98])
            channel_ranges = []
            rgb_channels = []
            for ch in range(3):
                c_lo, c_hi = (float(v) for v in np.percentile(data[ch, valid], percentiles))
                channel_ranges.append([c_lo, c_hi])
                rgb_channels.append(continuous_rgb(data[ch : ch + 1], (c_lo, c_hi), opts["gamma"])[:, :, 0])
            rgb = np.stack(rgb_channels, axis=2)
            stretch = f"per-channel P{percentiles[0]}-P{percentiles[1]} on jointly valid sampled pixels"
            warnings.append("Automatic bounds are scene-dependent, not cloud removal; use a fixed range for cross-date comparisons.")
            warnings.append("Per-channel RGB stretch equalizes bands independently, altering natural inter-band color ratios.")
            if any(hi == lo for lo, hi in channel_ranges):
                warnings.append("Degenerate percentile range: valid pixels shown at neutral mid-gray; use an explicit range to inspect variation.")
            recipe.update(calibration=calibration, transform=opts["transform"], channel_ranges=channel_ranges,
                          stretch=stretch, gamma=opts["gamma"], units=[info[i]["unit"] for i in selected])
        else:
            if "range" in opts:
                low, high = opts["range"]
                stretch = "fixed shared range"
            else:
                percentiles = opts.get("percentiles", [2, 98])
                low, high = (float(v) for v in np.percentile(data[:, valid], percentiles))
                stretch = f"shared P{percentiles[0]}-P{percentiles[1]} on jointly valid sampled pixels"
                warnings.append("Automatic bounds are scene-dependent, not cloud removal; use a fixed range for cross-date comparisons.")
            if high == low:
                warnings.append("Degenerate percentile range: valid pixels shown at neutral mid-gray; use an explicit range to inspect variation.")
            rgb = continuous_rgb(data, (low, high), opts["gamma"])
            if opts["transform"] == "linear" and high > low and max(selected + ([mask["band"]] if mask else [])) <= 64:
                recipe["map_rendering"] = {"mode": "fixed", "bands": selected, "range": [float(low), float(high)],
                                           "gamma": opts["gamma"], "calibration": calibration_mode}
                if mask:
                    recipe["map_rendering"]["mask"] = mask
            recipe.update(calibration=calibration, transform=opts["transform"], range=[float(low), float(high)],
                          stretch=stretch, gamma=opts["gamma"], units=[info[i]["unit"] for i in selected])
            if view == "rgb" and not native:
                warnings.append("RGB composite, not certified true color: shared bounds avoid independent channel equalization; black-point subtraction, clipping and gamma can still change color ratios.")
        if calibration_mode == "metadata":
            warnings.append("Only stored scale/offset applied; identity defaults do not establish reflectance/radiometric calibration.")
    if not valid.any():
        raise ValueError("no valid pixels remain for preview")
    recipe["valid_percent"] = float(valid.mean() * 100)
    output = io.BytesIO()
    Image.fromarray(rgba_with_mask(rgb, alpha, valid)).save(output, format="PNG", optimize=True)
    return output.getvalue(), recipe


def inspect_raster(path: Path | str, *, options: dict | None = None,
                   max_pixels: int = _MAX_PIXELS, preview: bool = True) -> RasterInspection:
    """Return bounded raw statistics plus an optional RGBA PNG and explicit recipe.

    The output uses at most three image bands; automatic single-band fallback
    stays within the inspected bands and the source-read budget. Oversized
    sources without a suitable overview return sparse statistics or metadata
    only. No sensor guessing, sidecar discovery or session mutation.
    """
    try:
        opts = _options(options)
        if type(max_pixels) is not int or max_pixels < 1:
            raise ValueError("max_pixels must be a positive integer")
        pixels = min(max_pixels, _MAX_PIXELS)
    except ValueError as exc:
        return RasterInspection(f"Error: {exc}", error="invalid_raster_options")
    try:
        import rasterio
        import numpy  # noqa: F401
    except ImportError:
        return RasterInspection("GeoTIFF inspection requires rasterio and numpy; install with: pip install rasterio numpy", error="missing_raster_dependency")
    p = Path(path)
    try:
        with rasterio.open(p) as src, ExitStack() as stack:
            bounds = src.bounds
            title = "GeoTIFF Raster" if src.driver == "GTiff" else "Raster"
            lines = [
                f"{title}: {p.name} (Driver: {src.driver})",
                f"Dimensions: {src.width} x {src.height} px | Bands: {src.count} | Resolution: {src.res}",
                f"CRS: {src.crs or 'Unspecified (Local/Raw)'}",
                f"Transform (affine): {tuple(src.transform)[:6]}",
                f"Bounding Box: left={bounds.left:.6g}, bottom={bounds.bottom:.6g}, right={bounds.right:.6g}, top={bounds.top:.6g}",
            ]
            if not src.count:
                lines.append("No raster bands. Select a subdataset explicitly using a dedicated preprocessing script.")
                return RasterInspection("\n".join(lines), error="no_raster_bands")
            indexes = set(range(1, min(src.count, _MAX_BANDS) + 1))
            indexes.update(i for i in opts.get("bands", []) if type(i) is int and i <= src.count)
            info = _band_info(src, sorted(indexes))
            if src.count > _MAX_BANDS:
                lines.append(f"Metadata/statistics limited to first {_MAX_BANDS} bands plus explicit integer selections; use file indexes for other bands.")
            if opts["view"] == "metadata":
                lines.append("\nSource Band Metadata (no pixel sampling):")
                lines.extend(_band_line(src, i, meta) for i, meta in info.items())
                lines.append("\nMetadata-only request: no image generated.")
                return RasterInspection("\n".join(lines))
            # Count potential preview fallback bands and auxiliary reads as well as statistics.
            read_indexes = list(indexes)
            if preview:
                alpha = alpha_policy(src, ())[0]
                mask = opts.get("mask", {}).get("band")
                read_indexes.extend(i for i in (alpha, mask) if i is not None and i <= src.count)
            grid, overview = _inspection_grid(src, sorted(read_indexes), 2 if preview else 1, p, stack)
            scanline_shape = None
            if grid is None:
                selected = []
                mask = None
                if preview:
                    try:
                        selected, _, _ = _select(src, info, opts, [])
                        mask = opts.get("mask", {}).get("band")
                        if mask is not None and mask > src.count:
                            raise ValueError("mask.band exceeds file band count")
                    except ValueError as exc:
                        return RasterInspection("\n".join([*lines, f"Preview unavailable: {exc}"]),
                                                error="raster_preview_unavailable")
                scanline_shape = _scanline_grid(src, set(read_indexes), selected, mask, pixels)
                if scanline_shape is not None:
                    grid = src
            if grid is None:
                stats, per_band, windows = _sparse_statistics(src, info)
                lines.extend(stats)
                lines.append("\nFull-extent PNG omitted: estimated source block decoding exceeds the read budget. Use the workbench map's on-demand tiles, or prepare a cropped copy or overviews for a full-extent preview.")
                recipe = {"sampling_mode": "sparse_block_grid" if windows else "metadata_only",
                          "sample_windows": windows, "sample_points_per_band": per_band,
                          "preview_omitted": True, "full_extent": False}
                return RasterInspection("\n".join(lines), recipe=recipe)

            if overview is not None:
                lines.append(f"\nSampling source: explicitly opened overview (decimation factor {overview}, {grid.width} x {grid.height}); values may already be resampled. Header above is from the native dataset.")
            if scanline_shape is not None:
                lines.append("\nSampling source: reduced full-extent nearest-neighbor grid, read as bounded scanlines. Fine details may be missed.")
            preview_shape = scanline_shape or _shape(grid.width, grid.height, pixels)
            shared = {}

            def read(dataset, index, shape, *, ignore_alpha=False):
                if scanline_shape is not None:
                    # Only alpha-derived masks react to ignore_alpha in read_raw_band.
                    bypass = ignore_alpha and any(flag.name == "alpha" for flag in dataset.mask_flag_enums[index - 1])
                    key = (index, bypass)
                    if key not in shared:
                        shared[key] = _read_scanlines(dataset, index, scanline_shape, ignore_alpha=bypass)
                    return shared[key]
                key = (index, ignore_alpha)
                if shape == preview_shape and key in shared:
                    return shared[key]
                band = _read_band(dataset, index, shape, ignore_alpha=ignore_alpha)
                if preview and shape == preview_shape and band.size <= 65_536 and len(shared) < 4:
                    shared[key] = band
                return band

            lines.extend(_statistics(grid, info, pixels, read=read))
            warnings = []
            try:
                if not preview:
                    lines.append("\nPreview disabled by caller; no image generated.")
                    return RasterInspection("\n".join(lines))
                png, recipe = _render(grid, info, opts, preview_shape, warnings, read=read)
                if scanline_shape is not None:
                    recipe.update(sampling_mode="bounded_scanlines", full_extent=True)
                if overview is not None:
                    recipe["overview_factor"] = overview
            except Exception as exc:
                lines.append(f"\nPreview unavailable: {type(exc).__name__}: {exc}. Metadata/raw statistics retained. Specify an explicit raster recipe or preprocess the product.")
                lines.extend(f"Warning: {warning}" for warning in warnings)
                return RasterInspection("\n".join(lines), error="raster_preview_unavailable")
            import json
            lines.extend([
                "\nRaster Preview Recipe (display only; quantitative analysis must use source/calibrated data):",
                json.dumps(recipe, ensure_ascii=False, allow_nan=False),
                "NoData/nonfinite and joint RGB-invalid pixels are transparent. No zero-is-NoData assumption.",
                "Scalar legend: black=range low, white=range high (except degenerate range); categorical legends use raw source codes." if recipe["view"] != "rgb" else "Channels are listed in R,G,B order; a composite is not proof of natural-color semantics.",
            ])
            lines.extend(f"Warning: {warning}" for warning in warnings)
            return RasterInspection("\n".join(lines), png=png, recipe=recipe)
    except Exception as exc:
        return RasterInspection(f"Error inspecting GeoTIFF {p.name}: {type(exc).__name__}: {exc}", error="raster_read_error")
