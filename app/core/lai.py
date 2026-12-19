"""Versioned physical leaf area index on the Madagascar forecast grid."""

import json
import logging

import numpy as np
import pandas as pd
import rasterio
import xarray as xr
from rasterio.transform import from_origin
from rasterio.warp import reproject

from app.core.modis import TILES, produced, signature
from app.core.products import ROOT, atomic_nc

DIRECTORY = ROOT / "lai"
MAX_AGE = pd.Timedelta(days=32)
MODIS = "MOD15A2H.061"
CDS = "CDS Sentinel-3 v4.1"
PLATFORMS = {"MOD15A2H": "terra", "MYD15A2H": "aqua", "MCD15A2H": "combined"}
PREFERENCE = [MODIS, "MYD15A2H.061", "MCD15A2H.061", CDS]
logger = logging.getLogger(__name__)


def modis_lai(raw, qc, extra):
    # Main algorithm, including saturation. Exclude coastal, cloudy, snow and shadow pixels.
    # Bit 1 identifies the instrument (Terra/Aqua), bit 5 allows saturation.
    ok = (raw >= 0) & (raw <= 100) & ((qc & 0xDD) == 0) & ((extra & 0x77) == 0)
    return np.where(ok, raw.astype("float32") * 0.1, np.nan)


def grid_lai(values, latitude, longitude, grid, sources=None):
    """Area-weighted mean and valid area fraction in each forecast cell."""
    if latitude[0] < latitude[-1]:
        latitude, values = latitude[::-1], values[::-1]
        if sources is not None:
            sources = sources[::-1]
    y, x = grid.latitude.values, grid.longitude.values
    dy, dx = y[0] - y[1], x[1] - x[0]
    i = np.floor((y[0] + dy / 2 - latitude) / dy).astype(int)
    j = np.floor((longitude - x[0] + dx / 2) / dx).astype(int)
    if np.any(np.diff(latitude) >= 0) or np.any(np.diff(longitude) <= 0):
        raise ValueError("Invalid LAI coordinates")
    size = len(y) * len(x)
    total, valid, sums = np.zeros((3, size))
    provenance = np.zeros(size, dtype="int32")
    for k in range(0, len(i), 256):
        r = i[k : k + 256, None]
        inside = (r >= 0) & (r < len(y)) & (j >= 0) & (j < len(x))
        cells = (r * len(x) + j)[inside]
        v = values[k : k + 256][inside]
        weights = np.broadcast_to(np.cos(np.radians(latitude[k : k + 256, None])), inside.shape)[inside]
        good = np.isfinite(v)
        if sources is not None:
            source = sources[k : k + 256][inside][good]
            np.bitwise_or.at(provenance, cells[good], np.left_shift(1, source.astype("int32")))
        total += np.bincount(cells, weights, minlength=size)
        valid += np.bincount(cells[good], weights[good], minlength=size)
        sums += np.bincount(cells[good], weights[good] * v[good], minlength=size)

    def field(a):
        return xr.DataArray(
            a.reshape(len(y), len(x)), dims=("latitude", "longitude"), coords=dict(latitude=y, longitude=x)
        )

    fraction = field(valid / np.where(total > 0, total, 1))
    lai = field(sums / np.where(valid > 0, valid, 1)).where(fraction >= 0.5)
    if not bool(lai.notnull().any()):
        raise ValueError("No supported LAI cells")
    lai.attrs.update(units="m2 m-2", long_name="Leaf area index")
    result = xr.Dataset(dict(lai=lai, lai_fraction=fraction))
    if sources is not None:
        result["lai_sources"] = field(provenance).where(lai.notnull(), 0)
    return result


def modis_periods(items, cutoff):
    groups = {}
    for item in items:
        platform, _, tile, *_ = item.id.split(".")
        if platform not in PLATFORMS or tile not in TILES or produced(item.id) > cutoff:
            continue
        end = pd.Timestamp(item.properties["end_datetime"][:10])
        if end >= cutoff.normalize() or cutoff - end > MAX_AGE:
            continue
        group = groups.setdefault((end, platform), {})
        if tile not in group or produced(item.id) > produced(group[tile].id):
            group[tile] = item
    for (end, platform), group in sorted(groups.items(), reverse=True):
        if set(group) == TILES:
            yield end, platform, [group[t] for t in sorted(group)]
        else:
            logger.warning("Incomplete %s LAI %s, missing %s", platform, end, TILES - group.keys())


def save_period(end, platform, group, grid, directory=DIRECTORY):
    ids = [i.id for i in group]
    path = directory / f"{end.date()}-{PLATFORMS[platform]}-{signature(ids)}-pixels.nc"
    if path.exists():
        return path
    transform = from_origin(42.975, -9.975, 1 / 240, 1 / 240)
    target = np.full((321 * 12, 161 * 12), np.nan, dtype="float32")
    for item in group:
        arrays = []
        geometry = None
        for band in ("Lai_500m", "FparLai_QC", "FparExtra_QC"):
            with rasterio.open(item.assets[band].href) as src:
                if band == "Lai_500m" and (not np.isclose(src.scales[0], 0.1) or src.offsets[0] != 0):
                    raise ValueError("Unexpected MODIS LAI encoding")
                if geometry and geometry != (src.transform, src.crs, src.shape):
                    raise ValueError("Mismatched MODIS QA grid")
                geometry = src.transform, src.crs, src.shape
                arrays.append(src.read(1))
        reproject(
            modis_lai(*arrays),
            target,
            src_transform=geometry[0],
            src_crs=geometry[1],
            src_nodata=np.nan,
            dst_transform=transform,
            dst_crs="EPSG:4326",
            dst_nodata=np.nan,
            init_dest_nodata=False,
        )
    lat = transform.f + transform.e * (np.arange(target.shape[0]) + 0.5)
    lon = transform.c + transform.a * (np.arange(target.shape[1]) + 0.5)
    ds = grid_lai(target, lat, lon, grid)
    ds["samples"] = xr.DataArray(
        target, coords={"y": lat, "x": lon}, dims=("y", "x"), attrs={"units": "m2 m-2"}
    )
    ds.attrs.update(
        source=platform + ".061",
        period_end=str(end.date()),
        items=" ".join(ids),
        available_utc=str(max(map(produced, ids))),
        reference_max=10.0,
    )
    atomic_nc(ds, path, compress=True)
    return path


def download_modis_lai(cutoff, grid):
    import planetary_computer
    from pystac_client import Client

    client = Client.open(
        "https://planetarycomputer.microsoft.com/api/stac/v1", modifier=planetary_computer.sign_inplace
    )
    items = client.search(
        collections=["modis-15A2H-061"],
        bbox=[43.1, -25.7, 50.8, -11.9],
        datetime=f"{(cutoff - MAX_AGE).date()}/{cutoff.date()}",
    ).items()
    saved = []
    for end, platform, group in modis_periods(items, cutoff):
        try:
            saved.append(save_period(end, platform, group, grid))
        except Exception:
            logger.exception("Skipping unreadable %s LAI period %s", platform, end)
    if not saved:
        raise ValueError("No complete MODIS LAI periods")
    return saved


def select_lai(cutoff, directory=DIRECTORY):
    """Select eligible snapshots, preferring the pixel cache over its older aggregates."""
    candidates = {}
    for path in directory.glob("*.nc"):
        with xr.open_dataset(path) as ds:
            end, available = pd.Timestamp(ds.period_end), pd.Timestamp(ds.available_utc)
            if ds.source not in PREFERENCE or end >= cutoff.normalize() or cutoff - end > MAX_AGE:
                continue
            if end <= available <= cutoff:
                key = end, PREFERENCE.index(ds.source)
                candidate = available, "samples" in ds, path
                candidates[key] = max(candidates.get(key, candidate), candidate)
    if not candidates:
        return None
    keys = sorted(candidates, reverse=True)
    paths = [candidates[key][-1] for key in keys]
    if PREFERENCE[keys[0][1]] == CDS:
        paths = paths[:1]
    else:
        paths = [p for key, p in zip(keys, paths) if PREFERENCE[key[1]] != CDS]
    primary = xr.load_dataset(paths[0])
    primary.attrs["filename"] = paths[0].name
    if len(paths) == 1:
        return primary.drop_vars("samples", errors="ignore").drop_dims(["x", "y"], errors="ignore")
    return modis_window(primary, paths)


def modis_window(primary, paths):
    """Prefer a complete cell from one period, then merge distinct screened sample locations."""
    if len(paths) > 30:
        raise ValueError("Too many sources for LAI provenance flags")
    result = primary[["lai", "lai_fraction"]].copy()
    flags = xr.zeros_like(result.lai, dtype="int32")
    inputs = []
    samples = None
    for i, path in enumerate(paths):
        ds = primary if i == 0 else xr.load_dataset(path)
        xr.align(result, ds, join="exact")
        if ds.reference_max != primary.reference_max:
            raise ValueError("Incompatible MODIS LAI normalization")
        inputs.append(dict(file=path.name, source=ds.source, end=ds.period_end, available=ds.available_utc))
        use = (flags == 0) & ds.lai.notnull() & (ds.lai_fraction >= 0.5)
        flags = xr.where(use, 1 << i, flags).astype("int32")
        for name in ("lai", "lai_fraction"):
            result[name] = result[name].where(~use, ds[name])
        if "samples" not in ds:
            continue
        if samples is None:
            samples = xr.full_like(ds.samples, np.nan)
            origin = np.zeros(samples.shape, dtype="uint8")
        xr.align(samples, ds.samples, join="exact")
        # Each 1/240 degree location contributes at most once to the area.
        take = np.isnan(samples.values) & np.isfinite(ds.samples.values)
        samples.values[take] = ds.samples.values[take]
        origin[take] = i
    if samples is not None:
        merged = grid_lai(samples.values, samples.y.values, samples.x.values, result, sources=origin)
        need = flags == 0
        for name in ("lai", "lai_fraction"):
            result[name] = result[name].where(~need, merged[name])
        flags = flags.where(~need, merged.lai_sources)
    result["lai_sources"] = flags
    result.attrs.pop("items", None)
    result.attrs.update(
        source="MODIS Terra/Aqua 061",
        available_utc=str(max(pd.Timestamp(x["available"]) for x in inputs)),
        inputs=json.dumps(inputs),
        oldest_end=inputs[-1]["end"],
    )
    return result
