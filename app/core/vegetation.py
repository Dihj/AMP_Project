"""MOD/MYD13Q1 collection 6.1. Always inspect storage before CF decoding."""

import numpy as np
import xarray as xr


def quality_rank(quality, reliability):
    q = quality.fillna(65535).astype("uint16")
    # Land only, no adjacent or mixed cloud, snow/ice or shadow.
    clear = (((q >> 11) & 7) == 1) & ((q & 0xC500) == 0)
    good = clear & ((q & 3) == 0) & (reliability == 0)
    marginal = clear & ((q & 3) <= 1) & (reliability == 1)
    marginal &= (((q >> 2) & 15) <= 10) & (((q >> 6) & 3) < 3)
    return xr.where(good, 2, xr.where(marginal, 1, 0)).astype("uint8")


def normalize_ndvi(raw, *, packed=False, quality=None, reliability=None):
    scale = float(raw.attrs.get("scale_factor", 1))
    if float(raw.attrs.get("add_offset", 0)) != 0:
        raise ValueError("Unexpected NDVI offset")
    x = raw.astype("float32")
    for key in ("_FillValue", "missing_value"):
        if key in raw.attrs:
            x = x.where(x != raw.attrs[key])
    if packed or np.isclose(scale, 0.0001):
        if not (scale in (1, 10000) or np.isclose(scale, 0.0001)):
            raise ValueError("Unknown MODIS packing")
        x = x.where((x >= -2000) & (x <= 10000)) * np.float32(0.0001)
    elif scale == 10000:
        # Legacy pipeline stored physical floats with a MODIS divisor as CF multiplier.
        if raw.dtype.kind != "f" or bool(((x < -0.2) | (x > 1)).any()):
            raise ValueError("Ambiguous legacy NDVI storage. Regenerate from MODIS.")
    elif scale != 1 or (raw.dtype.kind in "iu" and not packed):
        raise ValueError("Unrecognized NDVI storage")
    x = x.where((x >= -0.2) & (x <= 1))
    if quality is not None or reliability is not None:
        if quality is None or reliability is None:
            raise ValueError("Both VI Quality and pixel reliability are required")
        x, quality, reliability = xr.align(x, quality, reliability, join="exact")
        x = x.where(quality_rank(quality, reliability) == 2)
    x.attrs = {
        "units": "1",
        "long_name": "Normalized Difference Vegetation Index",
        "valid_range": np.array([-0.2, 1], dtype="float32"),
    }
    x.encoding.clear()
    return x.rename("NDVI")


def read_ndvi(path):
    with xr.open_dataset(path, mask_and_scale=False) as ds:
        x = normalize_ndvi(ds.NDVI.load()).reset_coords(drop=True)
        result = x.to_dataset()
        for key in ("quality_rank", "acquisition_day", "source_period"):
            if key in ds:
                result[key] = ds[key].load()
        result.attrs = dict(ds.attrs)
        result.attrs.setdefault("qa", "legacy_unverified")
        result.attrs.setdefault("period_end", ds.NDVI.attrs.get("RANGEENDINGDATE", ""))
        result.attrs.setdefault("platform_product", ds.NDVI.attrs.get("SHORTNAME", "unknown"))
        return result


def grid_ndvi(x, grid):
    """Aggregate source pixel centres. Require a majority of valid positive samples."""
    lat = grid.latitude.values
    lon = grid.longitude.values
    dy, dx = lat[0] - lat[1], lon[1] - lon[0]
    rows = np.floor((lat[0] + dy / 2 - x.latitude.values) / dy).astype(int)
    cols = np.floor((x.longitude.values - lon[0] + dx / 2) / dx).astype(int)
    n = len(lat) * len(lon)
    total, count, sums = np.zeros((3, n))
    for i in range(0, len(rows), 256):
        r = rows[i : i + 256, None]
        inside = (r >= 0) & (r < len(lat)) & (cols >= 0) & (cols < len(lon))
        cells = (r * len(lon) + cols)[inside]
        samples = x.values[i : i + 256][inside]
        good = np.isfinite(samples) & (samples > 0) & (samples <= 1)
        total += np.bincount(cells, minlength=n)
        count += np.bincount(cells[good], minlength=n)
        sums += np.bincount(cells[good], weights=samples[good], minlength=n)

    def field(a):
        return xr.DataArray(
            a.reshape(len(lat), len(lon)),
            dims=("latitude", "longitude"),
            coords={"latitude": lat, "longitude": lon},
        )

    coverage = field(count / np.maximum(total, 1))
    return field(sums / np.maximum(count, 1)).where(coverage >= 0.5), coverage
