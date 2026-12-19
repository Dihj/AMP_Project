import logging
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

import matplotlib
import matplotlib.colors as mcolors
import numpy as np
import pandas as pd
import planetary_computer
import xarray as xr
from flask import Blueprint, jsonify
from pystac_client import Client


from app.core.products import DATA, ROOT, atomic_nc
from app.core.raster import overlay
from app.core.modis import MAX_AGE, complete_periods, save_period, window_files
from app.core.vegetation import read_ndvi

matplotlib.use("Agg")
logger = logging.getLogger(__name__)

ndvi_bp = Blueprint("ndvi", __name__)

NDVI_DIR = ROOT / "ndvi"
PLOT_CACHE = {}
MADAGASCAR_BBOX = [43.1, -25.7, 50.8, -11.9]


def download_and_save_ndvi(as_of=None):
    catalog = Client.open(
        "https://planetarycomputer.microsoft.com/api/stac/v1", modifier=planetary_computer.sign_inplace
    )
    cutoff = pd.Timestamp(as_of) if as_of else pd.Timestamp.now("UTC")
    if cutoff.tzinfo:
        cutoff = cutoff.tz_convert("UTC").tz_localize(None)
    today = cutoff.date()
    search = catalog.search(
        collections=["modis-13Q1-061"],
        bbox=MADAGASCAR_BBOX,
        datetime=f"{today - timedelta(days=MAX_AGE + 16)}/{today}",
    )
    saved = []
    for key, group in complete_periods(search.items(), cutoff):
        if pd.Timestamp(key[1]) < cutoff.normalize() - pd.Timedelta(days=MAX_AGE):
            continue
        try:
            saved.append(save_period(NDVI_DIR, key, group))
        except Exception:
            logger.exception("Could not process MODIS %s. Retrying at next refresh.", key)
    if not saved:
        raise ValueError("No recent, complete MODIS periods")
    return saved


def migrate():
    for name in ("latest", "previous"):
        src = DATA / "NDVI" / f"{name}_ndvi.nc"
        if src.exists():
            ds = read_ndvi(src)
            dest = NDVI_DIR / f"{ds.attrs['period_date']}-legacy.nc"
            if not dest.exists():
                atomic_nc(ds, dest)
                xr.testing.assert_allclose(ds.NDVI, read_ndvi(dest).NDVI)


@lru_cache(maxsize=2)
def cached_ndvi(filename):
    return read_ndvi(NDVI_DIR / Path(filename).name)


def available_ndvi(as_of):
    recent = window_files(NDVI_DIR, as_of)
    if recent:
        return recent
    # Legacy compatibility only. Never recycle a historical window as a new observation.
    files = {}
    for p in sorted([*NDVI_DIR.glob("*-qa.nc"), *NDVI_DIR.glob("*-legacy.nc")], reverse=True):
        if len(files) == 2:
            break
        with xr.open_dataset(p) as ds:
            end = ds.attrs.get("period_end")
            items = ds.attrs.get("items", "").split()
            produced = [pd.to_datetime(i.split(".")[-1], format="%Y%j%H%M%S") for i in items]
            if produced and max(produced) > as_of:
                continue
            if end and pd.Timestamp(end) + pd.Timedelta(days=1) <= as_of:
                files.setdefault(ds.attrs["period_date"], p.name)
    return list(files.values())


def get_ndvi_dataset():
    from app.api.fire_indices import _load_precomputed_fire_index_dataset

    name = _load_precomputed_fire_index_dataset().attrs.get("ndvi_file")
    if not name:
        raise FileNotFoundError("NDVI indisponible pour cette prévision")
    return cached_ndvi(name)


@ndvi_bp.route("/plot", methods=["GET"])
def get_ndvi_plot():
    try:
        ds = get_ndvi_dataset()
        age = pd.Timestamp.now("UTC").tz_localize(None) - pd.Timestamp(ds.attrs["period_end"])
        expired = age > pd.Timedelta(days=32)
        cache_key = (
            ds.attrs.get("source_files"),
            ds.attrs.get("as_of_day"),
            ds.period_date,
            ds.qa,
            expired,
        )
        if cache_key in PLOT_CACHE:
            return jsonify(PLOT_CACHE[cache_key])
        field = ds["NDVI"]
        if field.latitude[0] < field.latitude[-1]:
            field = field.reindex(latitude=field.latitude[::-1])

        vmin, vmax = -0.2, 1.0

        cmap = matplotlib.colormaps["YlGn"]
        norm = mcolors.Normalize(vmin=vmin, vmax=vmax)

        cmap = cmap.with_extremes(bad=(1, 1, 1, 0))

        bounds, data_url = overlay(field, cmap, norm)

        legend_ticks = []
        for val in np.linspace(vmin, vmax, 5):
            rgba = cmap(norm(val))
            legend_ticks.append({"value": round(float(val), 2), "color": mcolors.to_hex(rgba)})

        title = f"NDVI MODIS du {ds.period_date} au {ds.period_end}"
        if "source_periods" in ds.attrs:
            title = f"NDVI MODIS · observations du {ds.earliest_observation} au {ds.period_end} · qualité variable"
        elif ds.qa == "legacy_unverified":
            title += " · qualité non vérifiée"
        response_payload = {
            "status": "success",
            "bounds": bounds,
            "projection": "EPSG:3857",
            "imageUrl": data_url,
            "legend": legend_ticks,
            "unit": "NDVI",
            "stale": expired,
            "title": title,
            "source_periods": ds.attrs.get("source_periods", ds.period_date).split(),
            "quality": ds.qa,
        }

        PLOT_CACHE.clear()
        PLOT_CACHE[cache_key] = response_payload
        return jsonify(response_payload)

    except FileNotFoundError:
        return jsonify(status="error", error="Données indisponibles"), 503
    except Exception as e:
        logger.error(f"Failed to generate NDVI plot: {e}", exc_info=True)
        return jsonify({"status": "error", "error": str(e)}), 500
