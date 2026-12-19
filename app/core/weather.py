"""Daily inputs for Madagascar. Naive timestamps are UTC, day labels are local dates."""

import numpy as np
import pandas as pd
import xarray as xr

HOUR = pd.Timedelta(hours=1)
DAY = 24 * HOUR
NOON = 9 * HOUR
T, TD, U, V, RATE = FIELDS = [
    "temperature_2m",
    "dew_point_temperature_2m",
    "wind_u_10m",
    "wind_v_10m",
    "precipitation_surface",
]
NAMES = {
    "tas": "temp_2m_celsius",
    "wind": "wind_speed_10m",
    "hurs": "relative_humidity_2m",
    "pr": "precipitation_surface_mm",
}
UNITS = {"tas": "degC", "wind": "m/s", "hurs": "%", "pr": "mm"}


def init_time(ds):
    return pd.Timestamp(np.atleast_1d(ds.init_time.values)[0])


def first_day(init):
    return (init - NOON).ceil("D")


def run(ds):
    """Validate the Dynamical catalog contract. Do not infer rates from magnitudes."""
    if ds.sizes.get("init_time") != 1:
        raise ValueError("Exactly one AIFS cycle required")
    for key, units in zip(FIELDS, ["degree_Celsius"] * 2 + ["m s-1"] * 2 + ["kg m-2 s-1"]):
        attrs = ds[key].attrs
        if attrs.get("units") != units or attrs.get("step_type") != ("avg" if key == RATE else "instant"):
            raise ValueError(f"Unexpected units or interval convention for {key}")
    if ds[RATE].attrs.get("standard_name", "precipitation_flux") != "precipitation_flux":
        raise ValueError("Expected an interval precipitation flux")
    times = pd.DatetimeIndex(init_time(ds) + pd.to_timedelta(ds.lead_time.values))
    if len(times) < 2 or (np.diff(times.values) > np.timedelta64(6, "h")).any():
        raise ValueError("Missing AIFS timestep")
    if not times.is_monotonic_increasing or not times.is_unique or times[0] != init_time(ds):
        raise ValueError("Invalid AIFS lead times")
    if "valid_time" in ds and not np.array_equal(ds.valid_time.values.flatten(), times.values):
        raise ValueError("Inconsistent AIFS valid times")
    return (
        ds[FIELDS]
        .isel(init_time=0, drop=True)
        .reset_coords(drop=True)
        .assign_coords(lead_time=times)
        .rename(lead_time="utc")
    )


def interpolate(ds, at):
    t = ds.indexes["utc"]
    i = t.searchsorted(at)
    if i < len(t) and t[i] == at:
        return ds.isel(utc=i, drop=True)
    if i == 0 or i == len(t) or t[i] - t[i - 1] > 6 * HOUR:
        raise ValueError(f"No valid bracket for {at} UTC")
    w = (at - t[i - 1]) / (t[i] - t[i - 1])
    return ds.isel(utc=i - 1, drop=True) * (1 - w) + ds.isel(utc=i, drop=True) * w


def rain24(current, prior, end):
    """Integrate preceding-step mean rates. Split once at the current initialization."""
    cursor = end - DAY
    boundary = current.indexes["utc"][0]
    total = 0
    for ds, stop in ((prior, min(end, boundary)), (current, end)):
        if cursor >= stop:
            continue
        if ds is None:
            raise ValueError(f"Prior run required from {cursor}")
        t = ds.indexes["utc"]
        for i in range(1, len(t)):
            if t[i] <= cursor:
                continue
            if t[i - 1] > cursor or t[i] - t[i - 1] > 6 * HOUR:
                raise ValueError(f"Rainfall gap at {cursor}")
            right = min(t[i], stop)
            rate = ds[RATE].isel(utc=i, drop=True)
            total = total + rate.where(rate >= 0) * (right - cursor).total_seconds()
            cursor = right
            if cursor == stop:
                break
        if cursor != stop:
            raise ValueError(f"Incomplete rain through {stop}")
    return total


def derive(x):
    t, d = x[T], x[TD]
    rh = 100 * np.exp(17.67 * (d / (d + 243.5) - t / (t + 243.5)))
    return xr.Dataset({"tas": t, "hurs": rh.clip(0, 100), "wind": np.hypot(x[U], x[V])})


def daily_inputs(current, prior, dates, calendar=False):
    a = run(current)
    b = run(prior) if prior is not None else None
    if b is not None:
        xr.align(a, b, join="exact", exclude="utc")
    days = []
    for date in pd.DatetimeIndex(dates):
        at = date + NOON
        if calendar:
            # Native samples within the local day. Use earlier run before init only.
            start = date - 3 * HOUR
            samples = []
            for ds in (b, a):
                if ds is None:
                    continue
                t = ds.indexes["utc"]
                keep = (t >= start) & (t < start + DAY)
                if ds is b:
                    keep &= t < init_time(current)
                if keep.any():
                    samples.append(ds.isel(utc=keep))
            x = derive(xr.concat(samples, "utc"))
            day = xr.Dataset(
                {
                    "tas": x.tas.max("utc", skipna=False),
                    "hurs": x.hurs.min("utc", skipna=False),
                    "wind": x.wind.mean("utc", skipna=False),
                }
            )
            at = start + DAY
        else:
            day = derive(interpolate(a[[T, TD, U, V]], at))
        day["pr"] = rain24(a, b, at)
        days.append(day.expand_dims(time=[date]))
    result = xr.concat(days, "time")
    result.latitude.attrs = {"units": "degrees_north"}
    result.longitude.attrs = {"units": "degrees_east"}
    for k, units in UNITS.items():
        result[k].attrs = {"units": units}
    result.attrs = {
        "current_init_utc": str(init_time(current)),
        "prior_init_utc": str(init_time(prior)) if prior is not None else "",
        "rain_end_utc": "21:00" if calendar else "09:00",
        "sampling": "calendar" if calendar else "noon",
    }
    return result
