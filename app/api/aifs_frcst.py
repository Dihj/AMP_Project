# app/api/aifs_frcst.py

import logging
import tempfile
from functools import lru_cache
from pathlib import Path

import icechunk
import matplotlib
import matplotlib.colors as mcolors
import numpy as np
import pandas as pd
import xarray as xr
from flask import Blueprint, jsonify, request
from rasterio.features import geometry_mask
from rasterio.transform import from_bounds

from app.core.products import DATA, ROOT, stale
from app.core.raster import overlay
from app.core.weather import DAY, FIELDS, HOUR, NOON, daily_inputs, first_day
from app.scripts.spatial_calc import get_geojson_from_shapefile

matplotlib.use("Agg")

logger = logging.getLogger(__name__)

aifs_bp = Blueprint("aifs_forecast", __name__)

FORECAST_HORIZON_DAYS = 4
LOCAL_UTC_OFFSET_HOURS = 3
PLOT_CACHE = {}
LAT = np.linspace(-10, -26, 321)
LON = np.linspace(43, 51, 161)


@lru_cache(maxsize=1)
def land_grid():
    features = get_geojson_from_shapefile("districtMdg", base_dir=DATA)["features"]
    transform = from_bounds(42.975, -26.025, 51.025, -9.975, len(LON), len(LAT))
    land = geometry_mask(
        [f["geometry"] for f in features if f["geometry"]],
        out_shape=(len(LAT), len(LON)),
        transform=transform,
        invert=True,
    )
    return xr.DataArray(land, coords={"latitude": LAT, "longitude": LON}, dims=("latitude", "longitude"))


def regrid_and_mask_to_land(ds):
    return ds.interp(latitude=LAT, longitude=LON).where(land_grid())


class Archive:
    """Use the same regional native-grid AIFS cycles online or from an offline Zarr directory."""

    def __init__(self, directory=None):
        self.paths = {}
        if directory:
            lengths = {}
            for path in sorted(Path(directory).glob("*.zarr")):
                with xr.open_zarr(path, chunks=None, consolidated=False) as ds:
                    for stamp in ds.init_time.values:
                        stamp = pd.Timestamp(stamp)
                        if ds.sizes["lead_time"] > lengths.get(stamp, 0):
                            self.paths[stamp] = path
                            lengths[stamp] = ds.sizes["lead_time"]
            self.times = pd.DatetimeIndex(sorted(self.paths))
        else:
            storage = icechunk.s3_storage(
                bucket="dynamical-ecmwf-aifs-single",
                prefix="ecmwf-aifs-single-forecast/v0.1.0.icechunk",
                region="us-west-2",
                anonymous=True,
            )
            self.session = icechunk.Repository.open(storage=storage).readonly_session(branch="main")
            self.ds = xr.open_zarr(self.session.store, consolidated=False, chunks=None)
            self.times = pd.DatetimeIndex(self.ds.init_time.values)
        if not len(self.times):
            raise ValueError("Empty AIFS archive")

    def at_or_before(self, at):
        i = self.times.searchsorted(at, side="right") - 1
        if i < 0 or at - self.times[i] > 12 * HOUR:
            raise ValueError(f"Missing short-lead cycle for {at}")
        return self.times[i]

    @lru_cache(maxsize=4)
    def read(self, stamp, hours=30):
        if self.paths:
            ds = xr.open_zarr(self.paths[stamp], chunks=None, consolidated=False)
        else:
            ds = self.ds
        try:
            part = (
                ds[FIELDS]
                .sel(
                    init_time=[stamp],
                    lead_time=slice(None, hours * HOUR),
                    latitude=slice(-10, -26),
                    longitude=slice(43, 51),
                )
                .load()
            )
        finally:
            if self.paths:
                ds.close()
        if not self.paths:
            if not all(bool(np.isfinite(part[key].isel(lead_time=slice(1, None))).all()) for key in FIELDS):
                raise ValueError(f"Incomplete native AIFS run {stamp}")
            folder = ROOT / "aifs"
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / f"{stamp:%Y%m%d%H}_{hours}.zarr"
            if not dest.exists():
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    stage = Path(tmp) / "run"
                    part.drop_encoding().to_zarr(stage, consolidated=False)
                    stage.rename(dest)
        return regrid_and_mask_to_land(part)

    def historical(self, date):
        current = self.read(self.at_or_before(date + NOON))
        prior = self.read(self.at_or_before(date + NOON - DAY))
        return daily_inputs(current, prior, [date])

    def operational_cycle(self, now):
        # A late retry must still start today, even if tomorrow's cycle is available.
        local_day = now.tz_convert("Indian/Antananarivo").tz_localize(None).normalize()
        cutoff = min(now.tz_convert("UTC").tz_localize(None), local_day + NOON)
        stamp = self.at_or_before(cutoff)
        if first_day(stamp) != local_day:
            raise ValueError("No current AIFS forecast for Madagascar")
        return stamp

    def forecast(self, stamp=None):
        stamp = self.operational_cycle(pd.Timestamp.now("UTC")) if stamp is None else pd.Timestamp(stamp)
        dates = pd.date_range(first_day(stamp), periods=FORECAST_HORIZON_DAYS)
        prior_stamp = self.at_or_before(dates[0] + NOON - DAY)
        # Cover all calendar-day samples as well as the earlier noon window.
        hours = int(np.ceil((stamp - prior_stamp) / (6 * HOUR))) * 6
        prior = self.read(prior_stamp, max(30, hours))
        current = self.read(stamp, 120 if stamp.hour >= 12 else 96)
        return (daily_inputs(current, prior, dates), daily_inputs(current, prior, dates, calendar=True))


def download_historical_day_daily_means(target_date):
    from app.core.weather import NAMES

    return Archive().historical(pd.Timestamp(target_date).normalize()).rename(NAMES)


def get_daily_aifs_dataset():
    from app.api.fire_indices import _load_precomputed_fire_index_dataset
    from app.core.weather import NAMES

    return _load_precomputed_fire_index_dataset()[list(NAMES.values())]


def get_daily_noon_aifs_dataset():
    from app.api.fire_indices import _load_precomputed_fire_index_dataset
    from app.core.weather import NAMES

    ds = _load_precomputed_fire_index_dataset()
    return ds[list(NAMES)].rename(NAMES)


def get_daily_weather_field(var_name, day_num):
    if day_num < 0 or day_num >= FORECAST_HORIZON_DAYS:
        raise IndexError("Invalid forecast day")
    return get_daily_aifs_dataset()[var_name].isel(time=day_num)


@aifs_bp.route("/plot", methods=["GET"])
def get_forecast_plot():
    """Generates Base64 PNG overlay with ultra-fast responses via in-memory plot caching."""
    raw_var = request.args.get("variable", default="temp_2m_celsius")
    day_num = request.args.get("day", default=0, type=int)

    var_map = {
        "temp": "temp_2m_celsius",
        "Temp": "temp_2m_celsius",
        "temp_c": "temp_2m_celsius",
        "temp_2m_celsius": "temp_2m_celsius",
        "rr": "precipitation_surface_mm",
        "Rain": "precipitation_surface_mm",
        "rain": "precipitation_surface_mm",
        "precipitation_surface": "precipitation_surface_mm",
        "precipitation_surface_mm": "precipitation_surface_mm",
        "rh": "relative_humidity_2m",
        "RH": "relative_humidity_2m",
        "relative_humidity": "relative_humidity_2m",
        "relative_humidity_2m": "relative_humidity_2m",
        "wind": "wind_speed_10m",
        "Wind": "wind_speed_10m",
        "wind_speed_10m": "wind_speed_10m",
    }
    var_name = var_map.get(raw_var, raw_var)

    display_config = {
        "lai": ("YlGn", "m²/m²", "Indice foliaire (LAI)"),
        "precipitation_surface_mm": ("Blues", "mm", "Précipitations totales journalières"),
        "temp_2m_celsius": ("Spectral_r", "°C", "Température maximale journalière"),
        "wind_speed_10m": ("viridis", "m/s", "Vitesse moyenne journalière du vent"),
        "relative_humidity_2m": ("YlGnBu", "%", "Humidité relative minimale journalière"),
    }

    if var_name not in display_config:
        return jsonify(status="error", error="Champ invalide"), 400
    cmap_name, unit, title_name = display_config[var_name]

    try:
        snapshot = get_daily_aifs_dataset()
        if not 0 <= day_num < FORECAST_HORIZON_DAYS:
            raise IndexError("Invalid day")
        period_range = False
        if var_name == "lai":
            from app.api.fire_indices import _load_precomputed_fire_index_dataset

            snapshot = _load_precomputed_fire_index_dataset()
            if "lai" not in snapshot:
                raise FileNotFoundError("LAI indisponible")
            field = snapshot.lai
            title_name += f" · {snapshot.lai_source}"
            if snapshot.attrs.get("lai_oldest_end", snapshot.lai_end) != snapshot.lai_end:
                period_range = True
                title_name += f" · fins de période du {snapshot.lai_oldest_end} au {snapshot.lai_end}"
        else:
            field = snapshot[var_name].isel(time=day_num)
        if not np.isfinite(field).any():
            raise FileNotFoundError("Champ météo indisponible")
        cache_key = f"{snapshot.attrs['created_at_utc']}:{stale(snapshot)}:{var_name}_day{day_num}"

        if cache_key in PLOT_CACHE:
            return jsonify(PLOT_CACHE[cache_key])

        data_vals = field.values
        vmin = float(np.nanmin(data_vals)) if not np.all(np.isnan(data_vals)) else 0.0
        vmax = float(np.nanmax(data_vals)) if not np.all(np.isnan(data_vals)) else 1.0

        if vmin == vmax:
            vmax = vmin + 1.0

        cmap = matplotlib.colormaps[cmap_name]
        norm = mcolors.Normalize(vmin=vmin, vmax=vmax)

        bounds, data_url = overlay(field, cmap, norm)

        legend_ticks = []
        tick_vals = np.linspace(vmin, vmax, 5)
        for val in tick_vals:
            rgba = cmap(norm(val))
            hex_color = mcolors.to_hex(rgba)
            legend_ticks.append({"value": round(float(val), 1), "color": hex_color})

        real_date = (
            snapshot.lai_end if var_name == "lai" else pd.Timestamp(field.time.values).strftime("%Y-%m-%d")
        )

        response_payload = {
            "status": "success",
            "bounds": bounds,
            "projection": "EPSG:3857",
            "imageUrl": data_url,
            "legend": legend_ticks,
            "unit": unit,
            "title": title_name if period_range else f"{title_name} ({real_date})",
            "date": real_date,
            "stale": stale(snapshot),
            "aifs_init_time": snapshot.attrs["aifs_init_time"],
            "day_index": day_num,
        }

        if len(PLOT_CACHE) > 20:
            PLOT_CACHE.clear()
        PLOT_CACHE[cache_key] = response_payload
        return jsonify(response_payload)

    except (IndexError, KeyError):
        return jsonify(status="error", error="Champ ou jour invalide"), 400
    except FileNotFoundError:
        return jsonify(status="error", error="Données indisponibles"), 503
    except Exception:
        logger.exception("Raster rendering failed")
        return jsonify(status="error", error="Erreur de rendu de la carte"), 500
