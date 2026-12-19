"""Read every model field in a summary from a single published snapshot."""

import json
import logging

import numpy as np
from flask import Blueprint, jsonify, request
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from shapely.geometry import Point, shape

from app.api.fire_indices import _load_precomputed_fire_index_dataset
from app.api.firms import fire_points
from app.api.ndvi import cached_ndvi
from app.core.danger import SCALES
from app.core.products import stale
from app.core.weather import NAMES
from app.core.vod import PUBLIC

forecast_bp = Blueprint("forecast", __name__)
logger = logging.getLogger(__name__)


def compute_fire_proximity_firms(
    geometry_dict=None, lat=None, lon=None, max_radius_km=50.0, cell_bounds=None
):
    try:
        fires, fetched = fire_points()
        cell_count = None
        if geometry_dict:
            polygon = shape(geometry_dict)
            local = [f for f in fires if polygon.covers(Point(f["lon"], f["lat"]))]
            count = len(local)
            distance = 0 if count else None
        else:
            y = np.radians([p["lat"] for p in fires])
            x = np.radians([p["lon"] for p in fires])
            a = (
                np.sin((y - np.radians(lat)) / 2) ** 2
                + np.cos(y) * np.cos(np.radians(lat)) * np.sin((x - np.radians(lon)) / 2) ** 2
            )
            distances = 12742 * np.arcsin(np.sqrt(a))
            local = [f for f, km in zip(fires, distances) if km <= max_radius_km]
            count = len(local)
            if cell_bounds is not None:
                south, west, north, east = cell_bounds
                cell_count = sum(1 for f in local if south < f["lat"] <= north and west <= f["lon"] < east)
            distance = round(float(distances.min()), 2) if fires else None
        return dict(
            active_count=count,
            cell_count=cell_count,
            latest_acquisition_utc=max((f["acquisition_utc"] for f in local), default=None),
            min_distance_km=distance,
            fetched_utc=fetched,
            scope="polygon" if geometry_dict else "50km",
            status="observed",
        )
    except Exception:
        logger.exception("FIRMS unavailable")
        return dict(active_count=None, min_distance_km=None, status="unavailable")


def selection(ds, lat, lon, geometry):
    x, y = ds.longitude.values, ds.latitude.values
    dx, dy = x[1] - x[0], y[0] - y[1]
    if geometry:
        return geometry_mask(
            [geometry], (len(y), len(x)), from_origin(x[0] - dx / 2, y[0] + dy / 2, dx, dy), invert=True
        )
    mask = np.zeros((len(y), len(x)), bool)
    i, j = np.argmin(abs(y - lat)), np.argmin(abs(x - lon))
    if abs(y[i] - lat) <= dy / 2 and abs(x[j] - lon) <= dx / 2:
        mask[i, j] = True
    return mask


def compute_ndvi_trend_from_files(ds, lat, lon, geometry):
    if not ds.attrs.get("previous_ndvi_file") or not ds.attrs.get("ndvi_file"):
        return None
    try:
        new = cached_ndvi(ds.ndvi_file)
        old = cached_ndvi(ds.previous_ndvi_file)
        if new.qa != old.qa or new.period_date <= old.period_date:
            return None
        mask = selection(new, lat, lon, geometry)
        i, j = np.where(mask)
        if not i.size:
            return None
        # Match each selected pixel to its previous composite on common support.
        y, x = new.latitude.values[i], new.longitude.values[j]
        iy = old.indexes["latitude"].get_indexer(
            y, method="nearest", tolerance=abs(float(old.latitude.diff("latitude")[0])) / 2
        )
        ix = old.indexes["longitude"].get_indexer(
            x, method="nearest", tolerance=abs(float(old.longitude.diff("longitude")[0])) / 2
        )
        delta = new.NDVI.values[i, j] - old.NDVI.values[iy, ix]
        valid = (iy >= 0) & (ix >= 0) & np.isfinite(delta)
        if "acquisition_day" in new and "acquisition_day" in old:
            elapsed = new.acquisition_day.values[i, j] - old.acquisition_day.values[iy, ix]
            valid &= (elapsed > 0) & (elapsed <= 32)
            valid &= (new.quality_rank.values[i, j] == 2) & (old.quality_rank.values[iy, ix] == 2)
        return (
            round(float(np.average(delta[valid], weights=np.cos(np.radians(y[valid])))), 4)
            if valid.any()
            else None
        )
    except Exception:
        logger.exception("NDVI trend unavailable")
        return None


def summarize(field, mask, area, key, district, expired):
    valid = mask & np.isfinite(field)
    values, weights = field[valid], area[valid]
    result = dict(
        mean=None,
        maximum=None,
        p90=None,
        p95=None,
        coverage_pct=0,
        categories=[],
        alert=None,
        valid_km2=float(weights.sum()),
    )
    if not values.size:
        return result
    total = area[mask].sum()
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])

    def quantile(q):
        return float(values[order[np.searchsorted(cumulative, weights.sum() * q)]])

    result.update(
        mean=float(np.average(values, weights=weights)) if district else float(values[0]),
        maximum=float(values.max()),
        p90=quantile(0.90),
        p95=quantile(0.95),
        coverage_pct=float(100 * weights.sum() / total),
    )
    if key not in SCALES:
        return result
    levels = SCALES[key]["levels"]
    classes = np.searchsorted(levels, values, side="right") - 1
    for idx, lower in enumerate(levels):
        km = float(weights[classes == idx].sum())
        result["categories"].append(dict(level=idx, km2=km, pct=100 * km / total))
        if expired or key != "fwi":
            continue
        high = valid & (field >= lower)
        adjacent = (high[1:] & high[:-1]).any() or (high[:, 1:] & high[:, :-1]).any()
        if not district and high.any():
            result["alert"] = idx
        elif (
            district
            and adjacent
            and area[high].sum() >= 0.10 * total
            and (idx > 0 or result["coverage_pct"] >= 90)
        ):
            result["alert"] = idx
    return result


QUALITY_FIELDS = frozenset("""
    method cffdrs_commit issued_utc reference_method aifs_init_time created_at_utc fire_code_init_source fire_state_signature
    spinup_start state_source prior_init_utc rain_end_utc sampling fopi_quality fopi_method
    ndvi_quality ndvi_start ndvi_end ndvi_observation_start ndvi_source_periods
    ndvi_marginal_pct ndvi_older_period_pct lai_source lai_end lai_available_utc
    lai_reference_max lai_oldest_end reference experimental
""".split()).union(PUBLIC)


def public_quality(attrs):
    """Return scientific provenance without storage paths or internal attributes."""
    return {
        key: value.item() if isinstance(value, np.generic) else value
        for key, value in attrs.items()
        if key in QUALITY_FIELDS
    }


def summary(ds, lat, lon, geometry):
    mask = selection(ds, lat, lon, geometry)
    # Spherical 0.05 degree cells, include polygon centres only.
    y = ds.latitude.values
    dx = np.radians(abs(float(ds.longitude[1] - ds.longitude[0])))
    dy = abs(y[1] - y[0]) / 2
    area = np.broadcast_to(
        (6371**2 * dx * (np.sin(np.radians(y + dy)) - np.sin(np.radians(y - dy))))[:, None], mask.shape
    )
    dates = ds.indexes["time"].strftime("%Y-%m-%d").tolist()
    expired = stale(ds)
    result = dict(
        dates=dates,
        time=dates,
        stale=expired,
        quality=public_quality(ds.attrs),
        scales=SCALES,
        district=bool(geometry),
        statistics={},
        raw_data=[],
    )
    fields = dict(
        temperature=NAMES["tas"],
        rainfall=NAMES["pr"],
        rh=NAMES["hurs"],
        wind=NAMES["wind"],
        fwi="fwi",
        fopi="fopi",
        rain_noon="pr",
    )
    if "relatif" in ds:
        fields["relatif"] = "relatif"
    for name, var in fields.items():
        stats = [summarize(field, mask, area, name, bool(geometry), expired) for field in ds[var].values]
        if name in SCALES:
            result["statistics"][name] = stats
        # Do not average ordinal percentile categories.
        if name == "relatif" and geometry:
            for row in stats:
                row["mean"] = None
        result[name] = [row["mean"] for row in stats]
        for date, value in zip(dates, result[name]):
            parameter = {
                "temperature": "Temperature (°C)",
                "wind": "Wind Speed (m/s)",
                "rh": "Relative Humidity (%)",
                "rainfall": "Precipitation (mm)",
                "fwi": "FWI",
                "fopi": "FOPI · VOD",
                "rain_noon": "24h precipitation to noon (mm)",
                "relatif": "Relative FWI class",
            }[name]
            result["raw_data"].append(dict(time=date, parameter=parameter, value=value))
    for key in ("tas", "hurs", "wind"):
        if key in ds:
            result[key + "_noon"] = [
                summarize(field, mask, area, key, bool(geometry), expired)["mean"]
                for field in ds[key].values
            ]
    if "vod" in ds:
        result["vod"] = summarize(ds.vod.values, mask, area, "vod", bool(geometry), expired)["mean"]
        if "vod_coastal_estimate" in ds:
            coastal = ds.vod_coastal_estimate.values == 1
            result["vod_coastal_cells"] = int(np.count_nonzero(mask & coastal))
    if "lai" in ds:
        result["lai"] = summarize(ds.lai.values, mask, area, "lai", bool(geometry), expired)["mean"]
        result["lai_coverage_pct"] = summarize(
            ds.lai_fraction.values * 100, mask, area, "lai", bool(geometry), expired
        )["mean"]
        if "lai_sources" in ds:
            flags = ds.lai_sources.values[mask].astype("int32")
            used = int(np.bitwise_or.reduce(flags, initial=0))
            result["lai_periods"] = [
                {key: item[key] for key in ("source", "end", "available") if key in item}
                for i, item in enumerate(json.loads(ds.lai_inputs))
                if used & (1 << i)
            ]
            result["lai_composite_cells"] = int(np.count_nonzero(flags & (flags - 1)))
    if "ndvi_fraction" in ds:
        result["ndvi_coverage_pct"] = summarize(
            ds.ndvi_fraction.values * 100, mask, area, "ndvi", bool(geometry), expired
        )["mean"]
    if "ndvi_marginal_fraction" in ds:
        result["ndvi_marginal_pct"] = summarize(
            ds.ndvi_marginal_fraction.values * 100, mask, area, "ndvi", bool(geometry), expired
        )["mean"]
    cell_bounds = None
    if not geometry and mask.any():
        i, j = np.argwhere(mask)[0]
        x = ds.longitude.values
        half_width = abs(x[1] - x[0]) / 2
        cell_bounds = (y[i] - dy, x[j] - half_width, y[i] + dy, x[j] + half_width)
    result["fire_info"] = compute_fire_proximity_firms(geometry, lat, lon, cell_bounds=cell_bounds)
    result["ndvi_trend"] = compute_ndvi_trend_from_files(ds, lat, lon, geometry)
    return result


@forecast_bp.route("/api/forecast/summary", methods=["POST"])
def get_forecast_summary():
    data = request.get_json() or {}
    if not isinstance(data, dict):
        return jsonify(status="error", error="Requête invalide"), 400
    geometry = data.get("geometry")
    lat = lon = None
    try:
        if geometry:
            if shape(geometry).geom_type not in ("Polygon", "MultiPolygon"):
                raise ValueError
        else:
            lat, lon = float(data["lat"]), float(data["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
    except (ValueError, KeyError, TypeError):
        return jsonify(status="error", error="Coordonnées invalides"), 400
    try:
        ds = _load_precomputed_fire_index_dataset()
        result = summary(ds, lat, lon, geometry)
        return jsonify(status="success", name=data.get("name") or f"Point ({lat}, {lon})", **result)
    except FileNotFoundError:
        return jsonify(status="error", error="Prévision indisponible"), 503
    except Exception:
        logger.exception("Forecast processing error")
        return jsonify(status="error", error="Erreur de calcul de la prévision"), 500
