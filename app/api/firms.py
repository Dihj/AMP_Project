# app/api/firms.py

import io
import logging
import time

import pandas as pd
import requests
from flask import Blueprint, jsonify

logger = logging.getLogger(__name__)

# Define Flask Blueprint
firms_bp = Blueprint("firms", __name__)

# Global in-memory cache
FIRE_CACHE = {"last_fetched": 0, "data": []}

FIRMS_CSV_URL = "https://firms.modaps.eosdis.nasa.gov/data/active_fire/modis-c6.1/csv/MODIS_C6_1_Southern_Africa_24h.csv"

# Bounding box for Madagascar
MADAGASCAR_BBOX = {"lat_min": -25.7, "lat_max": -11.9, "lon_min": 43.1, "lon_max": 50.8}


def fire_points():
    now = time.time()
    if now - FIRE_CACHE["last_fetched"] >= 900:
        response = requests.get(FIRMS_CSV_URL, timeout=12)
        response.raise_for_status()
        df = pd.read_csv(io.StringIO(response.text))
        acq = pd.to_datetime(
            df.acq_date + df.acq_time.astype(str).str.zfill(4), format="%Y-%m-%d%H%M", utc=True
        )
        end = pd.Timestamp(now, unit="s", tz="UTC")
        if not acq.between(end - pd.Timedelta(days=1), end).any():
            raise ValueError("No recent acquisitions in regional feed")
        df = df.assign(acquisition_utc=acq)[acq.between(end - pd.Timedelta(days=1), end)]
        box = MADAGASCAR_BBOX
        df = df[
            df.latitude.between(box["lat_min"], box["lat_max"])
            & df.longitude.between(box["lon_min"], box["lon_max"])
        ]
        points = [
            dict(
                lat=float(r.latitude),
                lon=float(r.longitude),
                brightness=float(r.brightness),
                confidence=str(r.confidence),
                acq_time=f"{r.acq_date} {int(r.acq_time):04d}",
                acquisition_utc=r.acquisition_utc.isoformat(),
            )
            for r in df.dropna(subset=["brightness"]).itertuples()
        ]
        FIRE_CACHE.update(last_fetched=now, data=points)
    cutoff = (pd.Timestamp(now, unit="s", tz="UTC") - pd.Timedelta(days=1)).isoformat()
    recent = [p for p in FIRE_CACHE["data"] if p["acquisition_utc"] >= cutoff]
    return recent, pd.Timestamp(FIRE_CACHE["last_fetched"], unit="s", tz="UTC").isoformat()


@firms_bp.route("/api/active-fires-24h")
def get_active_fires_24h():
    try:
        points, fetched = fire_points()
        return jsonify(status="success", fires=points, count=len(points), fetched_utc=fetched)
    except Exception:
        logger.exception("FIRMS unavailable")
        return jsonify(status="error", error="Détections indisponibles"), 503
