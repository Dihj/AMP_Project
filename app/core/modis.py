"""MOD13Q1 / MYD13Q1. Project every tile and QA band once onto the same grid."""

import hashlib
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
import xarray as xr
from rasterio.transform import from_origin
from rasterio.warp import reproject

from app.core.products import atomic_nc
from app.core.vegetation import normalize_ndvi, quality_rank

logger = logging.getLogger(__name__)
TILES = {"h22v10", "h21v11", "h22v11"}
MAX_AGE = 32
EPOCH = pd.Timestamp("1970-01-01")
# 24 by 24 samples per 0.05 degree FWI cell. Retain a margin around Madagascar.
TRANSFORM = from_origin(42.975, -9.975, 1 / 480, 1 / 480)
SHAPE = (321 * 24, 161 * 24)
BANDS = {
    "NDVI": ("int16", -3000),
    "VI_Quality": ("uint16", 65535),
    "pixel_reliability": ("int8", -1),
    "composite_day_of_the_year": ("int16", -1),
}


def produced(item_id):
    return pd.to_datetime(item_id.split(".")[-1], format="%Y%j%H%M%S")


def signature(names):
    return hashlib.sha256(" ".join(sorted(names)).encode()).hexdigest()[:16]


def complete_periods(items, cutoff):
    groups = {}
    for item in items:
        platform, _, tile, *_ = item.id.split(".")
        if tile not in TILES or platform not in {"MOD13Q1", "MYD13Q1"}:
            continue
        start, end = (item.properties[k + "_datetime"][:10] for k in ("start", "end"))
        if pd.Timestamp(end) >= cutoff.normalize() or produced(item.id) > cutoff:
            continue
        group = groups.setdefault((start, end, platform), {})
        if tile not in group or produced(item.id) > produced(group[tile].id):
            group[tile] = item
    for key, group in sorted(groups.items(), reverse=True):
        if missing := TILES - group.keys():
            logger.warning("Incomplete MODIS %s, retry next refresh. Missing %s", key, sorted(missing))
            continue
        yield key, [group[t] for t in sorted(group)]


def project_band(items, band):
    dtype, fill = BANDS[band]
    dest = np.full(SHAPE, fill, dtype=dtype)
    for item in items:
        with rasterio.open(item.assets["250m_16_days_" + band].href) as src:
            if src.scales[0] not in (1, 0.0001, 10000) or src.offsets[0] != 0:
                raise ValueError(f"Unexpected storage for {item.id} {band}")
            # Nearest neighbour for the original counts, QA bits and acquisition dates.
            # Initializing each warp separately would clear previously written tiles.
            reproject(
                rasterio.band(src, 1),
                dest,
                dst_transform=TRANSFORM,
                dst_crs="EPSG:4326",
                dst_nodata=fill,
                init_dest_nodata=False,
                error_threshold=0.0,
            )
    return xr.DataArray(dest, dims=("latitude", "longitude"))


def save_period(directory, key, items):
    start, end, platform = key
    ids = [i.id for i in items]
    path = directory / f"{start}-screened-{signature(ids)}.nc"
    if path.exists():
        return path
    raw, qa, rel, doy = (project_band(items, name) for name in BANDS)
    rank = quality_rank(qa, rel)
    year_start = pd.Timestamp(start).replace(month=1, day=1)
    day = doy.astype("int32") - 1 + (year_start - EPOCH).days
    valid = (day >= (pd.Timestamp(start) - EPOCH).days) & (day <= (pd.Timestamp(end) - EPOCH).days)
    ndvi = normalize_ndvi(raw, packed=True).where(valid & (rank > 0))
    if not bool(ndvi.notnull().any()):
        raise ValueError(f"No usable MODIS pixels for {start}")
    ds = ndvi.to_dataset().assign_coords(
        latitude=TRANSFORM.f + TRANSFORM.e * (np.arange(SHAPE[0]) + 0.5),
        longitude=TRANSFORM.c + TRANSFORM.a * (np.arange(SHAPE[1]) + 0.5),
    )
    ds["quality_rank"] = rank.where(ndvi.notnull(), 0)
    ds["acquisition_day"] = day.where(ndvi.notnull(), 0)
    ds.acquisition_day.attrs["long_name"] = "UTC day since 1970-01-01, zero means unavailable"
    ds.quality_rank.attrs["long_name"] = "2 good, 1 screened marginal, 0 unavailable"
    ds.attrs.update(
        period_date=start,
        period_end=end,
        platform_product=platform,
        items=" ".join(ids),
        qa="MODIS_screened_v3",
    )
    atomic_nc(ds, path, compress=True)
    return path


def combine_periods(periods, cutoff):
    """Retain good observations first, then screened marginal ones only in gaps."""
    today = (cutoff.normalize() - EPOCH).days
    out = None
    sources = []
    for data in periods:
        if out is None:
            out = data.copy(deep=True)
            out.NDVI.values.fill(np.nan)
            out.quality_rank.values.fill(0)
            out.acquisition_day.values.fill(0)
            out["source_period"] = xr.zeros_like(out.quality_rank, dtype="uint8")
        xr.align(out, data, join="exact")
        sources.append(data.period_date)
        day, rank = data.acquisition_day.values, data.quality_rank.values
        current = out.quality_rank.values
        select = (rank > current) | ((rank == current) & (day > out.acquisition_day.values))
        select &= (day >= today - MAX_AGE) & (day < today) & (rank > 0) & np.isfinite(data.NDVI.values)
        for name in ("NDVI", "acquisition_day", "quality_rank"):
            out[name].values[select] = data[name].values[select]
        out.source_period.values[select] = len(sources)
    if out is None or not np.any(out.quality_rank.values):
        raise ValueError("No recent MODIS pixels")
    count = int(np.count_nonzero(out.quality_rank.values))
    first = int(out.acquisition_day.values[out.quality_rank.values > 0].min())
    out.attrs.update(
        source_periods=" ".join(sources),
        as_of_day=str(cutoff.date()),
        earliest_observation=str((EPOCH + pd.Timedelta(days=first)).date()),
        marginal_pct=100 * int((out.quality_rank.values == 1).sum()) / count,
        older_period_pct=100 * int((out.source_period.values > 1).sum()) / count,
    )
    out.source_period.attrs["long_name"] = "One-based index into source_periods, zero means unavailable"
    return out


def window_files(directory: Path, cutoff):
    sources = {}
    for path in sorted(directory.glob("*-screened-*.nc"), reverse=True):
        with xr.open_dataset(path) as ds:
            start, end = pd.Timestamp(ds.period_date), pd.Timestamp(ds.period_end)
            if end < cutoff.normalize() - pd.Timedelta(days=MAX_AGE):
                continue
            items = ds.attrs["items"].split()
            latest = max(map(produced, items))
            if end >= cutoff.normalize() or latest > cutoff:
                continue
            if start not in sources or latest > sources[start][0]:
                sources[start] = latest, path, end, ds.platform_product
    if not sources:
        return []
    paths = [row[1] for row in sources.values()]
    filenames = [p.name for p in paths]
    output = directory / f"window-{cutoff.date()}-{signature(filenames)}.nc"
    if not output.exists():
        window = combine_periods((xr.load_dataset(p) for p in paths), cutoff)
        window.attrs["source_files"] = " ".join(filenames)
        window.attrs.pop("items", None)
        window.attrs["platform_product"] = " ".join(sorted({row[3] for row in sources.values()}))
        atomic_nc(window, output, compress=True)
    # Prefer the same platform, otherwise another non-overlapping period.
    start = next(iter(sources))
    previous = [
        p.name for _, p, end, platform in sources.values() if end < start and platform == sources[start][3]
    ]
    if not previous:
        previous = [p.name for _, p, end, _ in sources.values() if end < start]
    return [output.name, *previous[:1]]
