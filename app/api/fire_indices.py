import logging
from functools import lru_cache

import matplotlib.colors as mcolors
import numpy as np
import pandas as pd
import xarray as xr
from flask import Blueprint, jsonify, request

from app.api.ndvi import available_ndvi, cached_ndvi
from app.core.danger import SCALES, relative_classes
from app.core.fire_state_io import load_fire_initialization
from app.core.indices import calculate
from app.core.fopi import FORMULATION, fopi_lai
from app.core.lai import select_lai
from app.core.products import DATA, METHOD, PRODUCT, STATE, atomic_nc, stale
from app.core.raster import overlay
from app.core.vegetation import grid_ndvi
from app.core.weather import NAMES

fire_indices_bp = Blueprint("fire_indices", __name__, url_prefix="/api/fire-indices")
logger = logging.getLogger(__name__)
PLOT_CACHE = {}
FIRE_CLIM_PATH = DATA / "netcdf/climatology/FIRE_climV2.nc"


def load_monthly_fire_climatology_factor(fwi):
    with xr.open_dataset(FIRE_CLIM_PATH, mask_and_scale=False) as ds:
        # This specific generator incorrectly marks no detections (0) as fill.
        density = ds.fire_density.rename(lat="latitude", lon="longitude").load()
        if density.attrs.get("_FillValue") != 0 or not np.array_equal(density.time, np.arange(12)):
            raise ValueError("Unrecognized FIRE_climV2 schema")
        # Preserve the original scale (pooled positive pixel-months).
        upper = float(density.where(density > 0).quantile(0.95))
        if not np.isfinite(upper) or upper <= 0:
            raise ValueError("Empty fire climatology")
        factor = (density.where(density >= 0) / upper).clip(0, 1)
        grid = factor.interp(latitude=fwi.latitude, longitude=fwi.longitude)
        return grid.isel(time=fwi.time.dt.month.values - 1).assign_coords(time=fwi.time)


def calculate_fopi_improved(fwi, ndvi_ds, diagnostics=None):
    """Legacy NDVI score for reproducing historical comparisons only."""
    x = ndvi_ds.NDVI
    if bool(((x < -0.2) | (x > 1)).any()):
        raise ValueError("NDVI must be normalized before calculating risk")
    # Preserve missing observations. Nonpositive NDVI is insufficient evidence of fuel.
    vegetation, coverage = grid_ndvi(x, fwi)
    if diagnostics is not None:
        diagnostics["ndvi"] = vegetation.where(fwi.notnull().any("time"))
        diagnostics["ndvi_fraction"] = coverage.where(fwi.notnull().any("time"))
        if "quality_rank" in ndvi_ds:
            _, marginal = grid_ndvi(x.where(ndvi_ds.quality_rank == 1), fwi)
            diagnostics["ndvi_marginal_fraction"] = marginal / coverage.where(vegetation.notnull())
    fuel = ((0.85 - vegetation) / 0.65).clip(0, 1)
    climatology = load_monthly_fire_climatology_factor(fwi)
    score = 1 / (1 + np.exp(-(-3.5 + 0.08 * fwi + 2.5 * fuel + 2 * climatology)))
    score.attrs = {
        "units": "1",
        "long_name": "FOPI-style fire occurrence risk index (uncalibrated)",
        "formula": "logistic(-3.5 + 0.08 FWI + 2.5 fuel + 2 climatology)",
        "fuel": "clip((0.85 - positive NDVI)/0.65,0,1)",
        "climatology": "2001-2025 MODIS monthly counts / pooled positive p95, capped at 1",
    }
    return score


def build_product(noon, calendar, state, thresholds=None):
    xr.align(noon, calendar, join="exact")
    if calendar.attrs.get("current_init_utc") != noon.attrs["current_init_utc"]:
        raise ValueError("Mismatched AIFS runs")
    if pd.Timestamp(state.attrs["valid_date"]) != pd.Timestamp(noon.time.values[0]) - pd.Timedelta(days=1):
        raise ValueError("Operational state must end on the previous day")
    if calendar.attrs.get("sampling") != "calendar":
        raise ValueError("Separate calendar weather required")
    out = calculate(noon, state)
    if not np.isfinite(out.fwi).any(("latitude", "longitude")).all():
        raise ValueError("FWI day unavailable")
    init = pd.Timestamp(noon.attrs["current_init_utc"])
    out.attrs.update(
        method=METHOD,
        aifs_init_time=str(init),
        created_at_utc=pd.Timestamp.now("UTC").isoformat(),
        fire_code_init_source="operational_state",
        fire_state_signature=state.attrs["valid_date"],
        spinup_start=state.attrs["first_input"],
        state_source=state.attrs["source"],
        prior_init_utc=noon.attrs["prior_init_utc"],
        rain_end_utc="09:00",
        sampling="noon",
        fopi_quality="unavailable",
        fopi_method=FORMULATION,
        ndvi_quality="unavailable",
    )
    out["fopi"] = xr.full_like(out.fwi, np.nan)
    try:
        names = available_ndvi(init)
        if names:
            ndvi = cached_ndvi(names[0])
            out.attrs.update(
                ndvi_file=names[0],
                previous_ndvi_file=names[1] if len(names) > 1 else "",
                ndvi_start=ndvi.attrs["period_date"],
                ndvi_end=ndvi.attrs["period_end"],
                ndvi_quality=ndvi.attrs["qa"],
            )
            if "source_periods" in ndvi.attrs:
                out.attrs.update(
                    ndvi_observation_start=ndvi.earliest_observation,
                    ndvi_source_periods=ndvi.source_periods,
                    ndvi_marginal_pct=float(ndvi.marginal_pct),
                    ndvi_older_period_pct=float(ndvi.older_period_pct),
                )
            _, coverage = grid_ndvi(ndvi.NDVI, out.fwi)
            out["ndvi_fraction"] = coverage.where(out.fwi.notnull().any("time"))
    except Exception:
        logger.exception("NDVI layer unavailable")
        out.attrs.update(ndvi_quality="calculation_error")
    try:
        vegetation = select_lai(init)
        if vegetation is not None:
            xr.align(out, vegetation, join="exact")
            land = out.fwi.notnull().any("time")
            out["lai"] = vegetation.lai.where(land)
            out["lai_fraction"] = vegetation.lai_fraction.where(land)
            if "lai_sources" in vegetation:
                out["lai_sources"] = vegetation.lai_sources.where(land, 0)
                out.attrs.update(lai_inputs=vegetation.inputs, lai_oldest_end=vegetation.oldest_end)
            out["fopi"] = fopi_lai(out.fwi, out.lai, vegetation.reference_max)
            out.attrs.update(
                fopi_quality="lai_screened",
                lai_source=vegetation.source,
                lai_end=vegetation.period_end,
                lai_available_utc=vegetation.available_utc,
                lai_file=vegetation.filename,
                lai_reference_max=float(vegetation.reference_max),
            )
    except Exception:
        logger.exception("LAI-based occurrence index unavailable")
        out.attrs.update(fopi_quality="calculation_error")
    for k, name in NAMES.items():
        out[k] = noon[k]
        out[name] = calendar[k]
    if thresholds:
        with xr.open_dataset(thresholds) as reference:
            out["relatif"] = relative_classes(out.fwi, reference).load()
            source = "ERA5 " if reference.attrs.get("weather_source") == "reanalysis-era5-single-levels" else ""
            out.attrs.update(
                reference=f"{source}{reference.start_year}–{reference.end_year}",
                experimental=reference.attrs["experimental"],
            )
    for k in SCALES:
        if k in out:
            out[k].attrs.update(
                fire_code_init_source="operational_state", fire_state_signature=state.attrs["valid_date"]
            )
    return out


def compute_fire_indices(force_recompute=False, persist=False, *, inputs=None, thresholds=None):
    from app.api.aifs_frcst import Archive

    noon, calendar = inputs or Archive().forecast()
    state = load_fire_initialization(noon, STATE)
    ds = build_product(noon, calendar, state, thresholds)
    if persist:
        atomic_nc(ds, PRODUCT)
    return ds.fwi, ds.fopi, calendar, cached_ndvi(ds.ndvi_file) if ds.attrs.get("ndvi_file") else None


@lru_cache(maxsize=1)
def _snapshot(path, version):
    with xr.open_dataset(path) as src:
        if src.attrs.get("method") != METHOD or not {"fwi", "fopi"}.issubset(src):
            raise ValueError("Invalid or obsolete product")
        ds = src.load()
        if ds.attrs.get("fopi_method") != FORMULATION:
            ds["fopi"] = xr.full_like(ds.fwi, np.nan)
            ds.attrs.update(fopi_quality="legacy_rebuild_required")
    for k in SCALES:
        if k in ds:
            field = ds[k]
            valid = np.isfinite(field) & (field >= 0)
            if k == "fopi":
                valid &= field <= 1
            ds[k] = field.where(valid)
    PLOT_CACHE.clear()
    return ds


def _load_precomputed_fire_index_dataset():
    stat = PRODUCT.stat()
    return _snapshot(PRODUCT, (stat.st_ino, stat.st_mtime_ns))


def load_precomputed_fire_indices():
    ds = _load_precomputed_fire_index_dataset()
    return ds.fwi, ds.fopi


def get_fire_index_dates():
    return _load_precomputed_fire_index_dataset().indexes["time"].strftime("%Y-%m-%d").tolist()


def get_fire_index_field(index_type, day_num, ds=None):
    if ds is None:
        ds = _load_precomputed_fire_index_dataset()
    if index_type not in SCALES or index_type not in ds:
        raise FileNotFoundError("Indice indisponible")
    if not 0 <= day_num < ds.sizes["time"]:
        raise IndexError("Invalid day")
    return ds[index_type].isel(time=day_num)


@fire_indices_bp.route("/plot", methods=["GET"])
def get_fire_index_plot():
    index_type = request.args.get("index", "fwi").lower()
    day = request.args.get("day", 0, type=int)

    try:
        ds = _load_precomputed_fire_index_dataset()
        field = get_fire_index_field(index_type, day, ds)
        if not np.isfinite(field).any():
            raise FileNotFoundError(ds.attrs.get("fopi_quality", "Indice indisponible"))
        real_date = pd.Timestamp(field.time.values).strftime("%Y-%m-%d")
        fire_state_signature = getattr(field, "attrs", {}).get("fire_state_signature", "unknown")

        cache_key = (
            f"{ds.created_at_utc}:{stale(ds)}:{real_date}:{fire_state_signature}:{index_type}_day_{day}"
        )
        if cache_key in PLOT_CACHE:
            return jsonify(PLOT_CACHE[cache_key])

        scale = SCALES[index_type]
        levels, colors = scale["levels"], scale["colors"]
        labels = scale["labels"]
        if index_type != "relatif":
            labels = [f"{name} ≥ {level}" for name, level in zip(labels, levels)]
        title = {
            "fwi": "FWI",
            "fopi": "FOPI · FWI et indice foliaire",
            "relatif": f"FWI relatif · référence provisoire {ds.attrs.get('reference', '')}",
        }[index_type]
        unit = "score 0–1" if index_type == "fopi" else ""
        cmap = mcolors.ListedColormap(colors)
        norm = mcolors.BoundaryNorm([*levels, np.inf], cmap.N)
        cmap = cmap.with_extremes(bad=(1, 1, 1, 0))

        if index_type == "fopi":
            # Only the display copy gets an under-range colour. Leave water transparent.
            from app.api.aifs_frcst import land_grid

            land = land_grid().sel(latitude=field.latitude, longitude=field.longitude)
            field = xr.where(field.isnull() & land, -1.0, field)
            cmap = cmap.with_extremes(under=scale["unavailable"])
        bounds, data_url = overlay(field, cmap, norm)

        legend_ticks = []
        for i in range(len(colors)):
            val_repr = (levels[i] + levels[i + 1]) / 2 if i < len(levels) - 1 else levels[i]
            rgba = cmap(norm(val_repr))
            legend_ticks.append({"value": labels[i], "color": mcolors.to_hex(rgba)})

        if index_type == "fopi":
            legend_ticks.append({"value": "FOPI indisponible", "color": scale["unavailable"]})

        response_payload = {
            "status": "success",
            "stale": stale(ds),
            "aifs_init_time": ds.aifs_init_time,
            "quality": ds.fopi_quality if index_type == "fopi" else "model",
            "lai_end": ds.attrs.get("lai_end"),
            "lai_source": ds.attrs.get("lai_source"),
            "fopi_method": ds.attrs.get("fopi_method"),
            "ndvi_end": ds.attrs.get("ndvi_end"),
            "bounds": bounds,
            "projection": "EPSG:3857",
            "imageUrl": data_url,
            "legend": legend_ticks,
            "unit": unit,
            "title": f"{title} ({real_date})",
            "date": real_date,
            "day_index": day,
            "index": index_type,
            "fire_code_init_source": getattr(field, "attrs", {}).get("fire_code_init_source", "unknown"),
        }

        PLOT_CACHE[cache_key] = response_payload
        return jsonify(response_payload)

    except IndexError:
        return jsonify(status="error", error="Jour invalide"), 400
    except FileNotFoundError as e:
        logger.info(f"Precomputed fire-index product is unavailable: {e}")
        return jsonify(status="error", error="Indice indisponible"), 503

    except Exception:
        logger.exception("Raster rendering failed")
        return jsonify(status="error", error="Erreur de rendu de la carte"), 500
