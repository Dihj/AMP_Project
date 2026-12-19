"""One implementation for spin-up, daily state and forecast."""

import numpy as np
import pandas as pd
import xarray as xr
import xclim

from app.core.weather import UNITS

CODES = ("ffmc", "dmc", "dc")


def initial_codes(grid):
    return xr.Dataset(
        {
            k: xr.full_like(grid, value, dtype="float64").reset_coords(drop=True)
            for k, value in zip(CODES, (85, 6, 15))
        }
    )


def calculate(weather, seed):
    dates = pd.DatetimeIndex(weather.time.values)
    if not len(dates) or not dates.equals(pd.date_range(dates[0].normalize(), periods=len(dates))):
        raise ValueError("Expected consecutive daily inputs")
    if weather.attrs.get("sampling") != "noon" or weather.attrs.get("rain_end_utc") != "09:00":
        raise ValueError("Noon weather and 09 UTC rain end required")
    for k, units in UNITS.items():
        if weather[k].attrs.get("units") != units:
            raise ValueError(f"Expected {k} in {units}")
    xr.align(weather, seed, join="exact")
    lat = weather.latitude.assign_attrs(units="degrees_north")
    if not bool(((lat >= -90) & (lat <= 90)).all()):
        raise ValueError("Invalid latitude")
    ok = (
        np.isfinite(weather[list(UNITS)].to_dataarray()).all("variable")
        & (weather.hurs >= 0)
        & (weather.hurs <= 100)
        & (weather.wind >= 0)
        & (weather.pr >= 0)
    )
    valid_seed = (
        np.isfinite(seed[list(CODES)].to_dataarray()).all("variable")
        & (seed.ffmc >= 0)
        & (seed.ffmc <= 101)
        & (seed.dmc >= 0)
        & (seed.dc >= 0)
    )
    # xclim can replace a NaN seed with a start-up constant and
    # treat NaN rain as no rain. Explicitly mask the whole affected chain.
    valid = ok.astype(int).cumprod("time").astype(bool) & valid_seed
    with np.errstate(invalid="ignore", divide="ignore"):
        fields = xclim.compute.cffwis_indices(
            tas=weather.tas.astype(float),
            hurs=weather.hurs,
            sfcWind=weather.wind,
            pr=weather.pr.assign_attrs(units="mm/day"),
            lat=lat,
            **{k + "0": seed[k].astype(float).assign_attrs(units="1") for k in CODES},
        )
    out = xr.Dataset()
    for name, field in zip(("dc", "dmc", "ffmc", "isi", "bui", "fwi"), fields):
        field = field.where(valid & np.isfinite(field) & (field >= 0))
        field.attrs = {"units": "1", "long_name": name.upper()}
        out[name] = field.transpose("time", "latitude", "longitude")
    return out
