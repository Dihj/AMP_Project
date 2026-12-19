"""One implementation for spin-up, daily state and forecast."""

import numpy as np
import pandas as pd
import xarray as xr
from app.core.classic import daily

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
    if not len(dates) or not dates.equals(
        pd.date_range(dates[0].normalize(), periods=len(dates))
    ):
        raise ValueError("Expected consecutive daily inputs")
    if (
        weather.attrs.get("sampling") != "noon"
        or weather.attrs.get("rain_end_utc") != "09:00"
    ):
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
    valid = ok.astype(int).cumprod("time").astype(bool) & valid_seed
    spatial = ("latitude", "longitude")
    dims = ("time", *spatial)
    seed_arrays = [seed[k].transpose(*spatial).values.astype(float) for k in CODES]
    inputs = [
        weather[k].transpose(*dims).values.astype(float)
        for k in ("tas", "hurs", "wind", "pr")
    ]
    inputs[2] *= 3.6
    fields = daily(seed_arrays, inputs, lat.values, dates.month)
    out = xr.Dataset(coords={dim: weather[dim] for dim in dims})
    for name, field in zip((*CODES, "isi", "bui", "fwi"), fields):
        out[name] = xr.DataArray(field, dims=dims).where(
            valid & np.isfinite(field) & (field >= 0)
        )
        out[name].attrs = {"units": "1", "long_name": name.upper()}
    return out
