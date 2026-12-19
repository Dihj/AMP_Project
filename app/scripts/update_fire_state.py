"""Reconstruct or advance local-noon codes, never overwriting a legacy state."""

import argparse
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from app.api.aifs_frcst import Archive, land_grid
from app.core.fire_state_io import load_operational_state, save_operational_state
from app.core.classic import REFERENCE
from app.core.indices import calculate, initial_codes
from app.core.products import DATA, STATE, writer_lock
from app.core.weather import DAY, UNITS


def observed(date, source, path):
    """Only preprocessed, explicitly dated noon analyses are accepted."""
    names = (
        ("t2m_noon", "wind_noon", "rh_noon", "precip_24h")
        if source == "era5land"
        else ("temp", "wspd", "rhum", "rfe")
    )
    path = Path(path or DATA / "observed" / source / f"{source}_{date.date()}.nc")
    with xr.open_dataset(path) as ds:
        if ds.sizes.get("time") != 1 or pd.Timestamp(ds.time.values[0]) != date:
            raise ValueError(f"Wrong observation date in {path}")
        weather = ds[list(names)].rename(dict(zip(names, UNITS))).load()
    grid = land_grid()
    weather = weather.interp_like(grid).where(grid)
    weather.attrs["input_file"] = path.name
    return weather


def advance(target, get_weather, path=STATE, start=None, source="aifs_shortlead"):
    state = load_operational_state(path)
    if state is None:
        if start is None:
            raise ValueError(
                "No v3 state. Supply an explicit --start for reconstruction."
            )
        attrs = dict(
            initialization="standard_85_6_15",
            first_input=str(start.date()),
            cffdrs_commit=REFERENCE,
        )
    else:
        if start is not None:
            raise ValueError("Reconstruction requires a new output path")
        attrs = dict(state.attrs)
        if attrs["source"] != source:
            raise ValueError("Changing weather source requires reconstruction")
        last = pd.Timestamp(attrs["valid_date"])
        if target == last:
            return state
        if target < last:
            raise ValueError("Refusing to roll back a newer state")
        start = last + DAY
    if target < start:
        raise ValueError("Invalid reconstruction dates")
    for date in pd.date_range(start, target):
        weather = get_weather(date)
        if weather.sizes["time"] != 1 or pd.Timestamp(weather.time.values[0]) != date:
            raise ValueError(f"Wrong weather for {date.date()}")
        if state is None:
            state = initial_codes(weather.tas.isel(time=0, drop=True))
        codes = calculate(weather, state)
        expected = land_grid()
        xr.align(expected, codes, join="exact")
        if bool((expected & ~np.isfinite(codes.to_dataarray()).all("variable")).any()):
            raise ValueError(
                f"Incomplete land coverage for {date.date()}. Repair and retry."
            )
        attrs.update(
            source=source,
            previous_date=str((date - DAY).date()),
            last_input=str(date.date()),
            days_processed=(date - pd.Timestamp(attrs["first_input"])).days + 1,
        )
        for key in ("current_init_utc", "prior_init_utc", "rain_end_utc", "input_file"):
            if key in weather.attrs:
                attrs[key] = weather.attrs[key]
                if attrs["days_processed"] == 1:
                    attrs["first_" + key] = weather.attrs[key]
        state = save_operational_state(codes, date, attrs, path)
        logging.info("Saved %s from %s", date.date(), weather.attrs)
    return state


def update_state_for_date(
    target_date=None,
    source="aifs_shortlead",
    weather_path=None,
    *,
    start=None,
    path=STATE,
    archive=None,
):
    today = pd.Timestamp.now("Indian/Antananarivo").tz_localize(None).normalize()
    target = pd.Timestamp(target_date).normalize() if target_date else today - DAY
    if target + pd.Timedelta(hours=9) > pd.Timestamp.now("UTC").tz_localize(None):
        raise ValueError("Cannot advance state beyond the most recent local noon")
    with writer_lock(path):
        if start is None:
            existing = load_operational_state(path)
            if (
                existing is not None
                and existing.valid_date == str(target.date())
                and existing.attrs["source"] == source
            ):
                return existing
        if source == "aifs_shortlead":
            loader = (archive or Archive()).historical
        else:

            def loader(date):
                return observed(date, source, weather_path)

        return advance(
            target,
            loader,
            path,
            pd.Timestamp(start).normalize() if start else None,
            source,
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        default="aifs_shortlead",
        choices=["aifs_shortlead", "era5land", "enacts"],
    )
    parser.add_argument("--date", dest="target_date")
    parser.add_argument(
        "--start", help="First day of a new spin-up, with no existing output"
    )
    parser.add_argument("--path", type=Path, default=STATE)
    parser.add_argument("--weather-path")
    parser.add_argument("--archive", type=Archive)
    args = parser.parse_args()
    if args.start and args.source == "aifs_shortlead":
        first = pd.Timestamp(args.start).normalize()
        last = (
            pd.Timestamp(args.target_date).normalize()
            if args.target_date
            else pd.Timestamp.now("Indian/Antananarivo").tz_localize(None).normalize()
            - DAY
        )
        if first > last:
            parser.error("Spin-up begins after target")
        archive = args.archive or Archive()
        for date in pd.date_range(first - DAY, last):
            archive.at_or_before(date + pd.Timedelta(hours=9))
        args.archive = archive
        logging.info(
            "AIFS cycle index covers %s through %s. Validating actual fields on each advance.",
            first - DAY,
            last,
        )
    with writer_lock(args.path.parent / "refresh"):
        update_state_for_date(**vars(args))
