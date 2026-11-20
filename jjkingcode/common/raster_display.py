"""Local raster display semantics shared by thumbnails and fixed-style map tiles.

Callers choose the source grid/window. This module does not guess products,
reproject data, publish assets, or own any web/agent state.
"""
from __future__ import annotations

import math
import re


def band_labels(dataset, index):
    tags = {k.lower(): v for k, v in dataset.tags(index).items()}
    names = [dataset.descriptions[index - 1], tags.get("common_name"), tags.get("band_name"), tags.get("name")]
    return {
        "names": {n.strip().casefold() for n in names if n and n.strip()},
        "description": next((n for n in names if n and n.strip()), None),
        "spectral_label": any(re.fullmatch(r"b(?:and)?[ _-]?\d{1,3}[a-z]?", n.strip(), re.I) for n in names if n)
                          or any("wavelength" in key for key in tags),
    }


def alpha_policy(dataset, bands):
    alpha = [i for i, interpretation in enumerate(dataset.colorinterp, 1) if interpretation.name == "alpha"]
    conflict = any(band_labels(dataset, i)["spectral_label"] for i in alpha)
    return (alpha[0] if len(alpha) == 1 and alpha[0] not in bands and not conflict else None,
            conflict or any(i in bands for i in alpha), conflict)


def read_raw_band(dataset, index, *, ignore_alpha=False, **window):
    """Read raw samples, representing invalid source values as NaN, not zero."""
    import numpy as np
    from rasterio.enums import MaskFlags

    use_mask = not (ignore_alpha and MaskFlags.alpha in dataset.mask_flag_enums[index - 1])
    band = dataset.read(index, masked=use_mask, **window)
    if np.iscomplexobj(band):
        raise ValueError("complex raster requires explicit amplitude/phase preprocessing")
    result = np.asarray(np.ma.asarray(band).astype(np.float64).filled(np.nan))
    nodata = dataset.nodatavals[index - 1]
    if nodata is not None:
        result[result == nodata] = np.nan
    return result


def display_inputs(dataset, bands, read, *, mask=None):
    """Sample selected raw values, common validity and source opacity on one grid."""
    import numpy as np

    alpha_band, ignore_alpha, conflict = alpha_policy(dataset, bands)
    raw = np.stack([read(i, ignore_alpha=ignore_alpha) for i in bands])
    valid = np.all(np.isfinite(raw), axis=0)
    alpha = np.full(valid.shape, 255, dtype=np.uint8)
    if alpha_band is not None:
        opacity = read(alpha_band, ignore_alpha=False)
        dtype = np.dtype(dataset.dtypes[alpha_band - 1])
        maximum = np.iinfo(dtype).max if dtype.kind in "ui" else 1.0
        valid &= np.isfinite(opacity) & (opacity > 0)
        alpha = np.rint(np.clip(np.nan_to_num(opacity / maximum, nan=0), 0, 1) * 255).astype(np.uint8)
    if mask is not None:
        if not 1 <= mask["band"] <= dataset.count:
            raise ValueError("mask.band exceeds file band count")
        quality = read(mask["band"], ignore_alpha=ignore_alpha)
        valid &= np.isfinite(quality) & np.isin(quality, mask["valid_values"])
    return raw, valid, alpha, alpha_band, conflict


def calibrate(dataset, bands, raw, valid, *, calibration="metadata", transform="linear"):
    import numpy as np

    data = raw.copy()
    coefficients = []
    for channel, index in enumerate(bands):
        scale, offset = (dataset.scales[index - 1], dataset.offsets[index - 1]) if calibration == "metadata" else (1.0, 0.0)
        if not math.isfinite(scale) or not math.isfinite(offset):
            raise ValueError(f"nonfinite scale/offset for band {index}")
        with np.errstate(over="ignore", invalid="ignore"):
            data[channel] = data[channel] * scale + offset
        coefficients.append({"band": index, "scale": scale, "offset": offset})
    if transform != "linear":
        valid &= np.all(data > 0, axis=0)
        with np.errstate(divide="ignore", invalid="ignore"):
            data = (10 if transform == "power_db" else 20) * np.log10(data)
    valid &= np.all(np.isfinite(data), axis=0)
    return data, coefficients


def continuous_rgb(data, range_, gamma):
    """Map one gray band or three RGB bands through the same bounds and gamma."""
    import numpy as np

    low, high = range_
    if high == low:
        normalized = np.full_like(data, 0.5)
    else:
        with np.errstate(over="ignore", invalid="ignore"):
            span = high - low
            if math.isfinite(span):
                normalized = (data - low) / span
            else:
                normalized = (data / 2 - low / 2) / (high / 2 - low / 2)
            normalized = np.clip(normalized, 0, 1)
    normalized = np.nan_to_num(normalized, nan=0.0, posinf=1.0, neginf=0.0)
    display = np.rint(normalized ** (1 / gamma) * 255).astype(np.uint8)
    return np.moveaxis(display, 0, -1) if data.shape[0] == 3 else np.repeat(display[0, :, :, None], 3, axis=2)


def rgba_with_mask(rgb, alpha, valid):
    import numpy as np

    return np.dstack([np.where(valid[..., None], rgb, 0), np.where(valid, alpha, 0)])
