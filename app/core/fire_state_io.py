"""Operational state is an end-of-day code triplet valid at local noon."""

from pathlib import Path

import pandas as pd
import xarray as xr

from app.core.classic import REFERENCE
from app.core.indices import CODES
from app.core.products import METHOD, ROOT, STATE, atomic_nc
from app.core.weather import DAY


def load_operational_state(path=STATE):
    if not Path(path).exists():
        return None
    with xr.open_dataset(path) as ds:
        if ds.attrs.get("method") != METHOD or not set(CODES).issubset(ds):
            raise ValueError("Incompatible moisture state. Reconstruct in a new directory.")
        last = pd.Timestamp(ds.attrs.get("valid_date"))
        first = pd.Timestamp(ds.attrs.get("first_input"))
        if (
            pd.isna(last)
            or pd.isna(first)
            or first > last
            or ds.attrs.get("cffdrs_commit") != REFERENCE
            or ds.attrs.get("initialization") != "standard_85_6_15"
            or ds.attrs.get("last_input") != str(last.date())
            or ds.attrs.get("previous_date") != str((last - DAY).date())
            or ds.attrs.get("days_processed") != (last - first).days + 1
            or not ds.attrs.get("source")
        ):
            raise ValueError("Missing or inconsistent moisture-state history")
        return ds.load()


def load_fire_initialization(weather, path=STATE):
    state = load_operational_state(path)
    expected = pd.Timestamp(weather.time.values[0]) - DAY
    if state is None or pd.Timestamp(state.attrs["valid_date"]) != expected:
        raise ValueError(f"Need continuous state valid {expected.date()}")
    xr.align(weather, state, join="exact")
    return state


def save_operational_state(codes, date, attrs, path=STATE):
    out = codes[list(CODES)].isel(time=-1, drop=True)
    out.attrs = dict(
        attrs, method=METHOD, valid_date=str(date.date()), created_utc=pd.Timestamp.now("UTC").isoformat()
    )
    atomic_nc(out, path)
    return out


def save_climatology(ffmc_clim, dmc_clim, dc_clim, period_label):
    for k, da in zip(CODES, (ffmc_clim, dmc_clim, dc_clim)):
        ds = da.rename(k + "_clim").to_dataset()
        ds.attrs.update(period=period_label, method=METHOD)
        atomic_nc(ds, ROOT / f"{k}_climatology.nc")
