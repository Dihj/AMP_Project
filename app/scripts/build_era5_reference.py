"""Reconstruct the 1991–2020 monthly FWI reference from CDS hourly ERA5."""

import argparse
import logging
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from app.core.indices import CODES, calculate, initial_codes
from app.core.products import METHOD, ROOT, atomic_nc, writer_lock
from app.core.weather import DAY, HOUR, NOON, T, TD, U, V, UNITS, derive
from app.scripts.build_thresholds import build

SOURCE = "reanalysis-era5-single-levels"
RECIPE = "era5-hourly-09Z-cffdrs-1991-2020-v3"
VARIABLES = [
    "2m_temperature",
    "2m_dewpoint_temperature",
    "10m_u_component_of_wind",
    "10m_v_component_of_wind",
    "total_precipitation",
]
AREA = [-10, 43, -26, 51]  # north, west, south, east


def read_download(path):
    """CDS may separate accumulated and instantaneous variables into ZIP members."""

    def read(file):
        with xr.open_dataset(file) as ds:
            if "valid_time" in ds.dims:
                ds = ds.rename(valid_time="time")
            return ds.reset_coords(drop=True).load()

    if not zipfile.is_zipfile(path):
        return read(path)
    parts = []
    with zipfile.ZipFile(path) as archive:
        for member in archive.namelist():
            if member.endswith(".nc"):
                file = path.with_suffix(".nc")
                with archive.open(member) as src, file.open("wb") as dest:
                    shutil.copyfileobj(src, dest)
                parts.append(read(file))
    if not parts:
        raise ValueError("CDS archive contains no NetCDF fields")
    return xr.merge(parts, join="exact", compat="equals")


def reduce_month(raw, start):
    """Keep 09 UTC weather and split hourly precipitation at the noon boundary."""
    end = start + pd.offsets.MonthBegin()
    hours = pd.date_range(start, end, freq="h", inclusive="left")
    if not raw.indexes["time"].equals(hours):
        raise ValueError(f"Incomplete hourly ERA5 month {start:%Y-%m}")
    for name, unit in (
        ("t2m", "K"),
        ("d2m", "K"),
        ("u10", "m s-1"),
        ("v10", "m s-1"),
        ("tp", "m"),
    ):
        var = raw[name]
        if (
            set(var.dims) != {"latitude", "longitude", "time"}
            or str(var.attrs.get("units")).replace("m s**-1", "m s-1") != unit
        ):
            raise ValueError(f"Unexpected ERA5 dimensions or units for {name}")
        step = "accum" if name == "tp" else "instant"
        if var.attrs.get("GRIB_stepType", step) != step:
            raise ValueError(f"Unexpected ERA5 step type for {name}")
    dates = pd.date_range(start, end, inclusive="left")
    instant = raw.sel(time=dates + NOON).assign_coords(time=dates)
    weather = derive(
        xr.Dataset(
            {
                T: instant.t2m.astype(float) - 273.15,
                TD: instant.d2m.astype(float) - 273.15,
                U: instant.u10,
                V: instant.v10,
            }
        )
    )
    # ERA5 single levels (not ERA5-Land) report metres in the preceding hour.
    rain = raw.tp.transpose("time", "latitude", "longitude").astype(float)
    if not np.isfinite(rain).all() or (rain < 0).any():
        raise ValueError(f"Missing or negative hourly rain in {start:%Y-%m}")
    hourly = rain.values.reshape(len(dates), 24, *rain.shape[1:])
    cut = int(NOON / HOUR) + 1
    for name, section in (("early", hourly[:, :cut]), ("late", hourly[:, cut:])):
        weather[name] = (rain.dims, section.sum(axis=1) * 1000)
    if not np.isfinite(weather.to_dataarray()).all():
        raise ValueError(f"Incomplete noon weather in {start:%Y-%m}")
    weather.attrs.update(source=SOURCE, recipe=RECIPE)
    return weather


def get_month(directory, start, client):
    path = directory / f"{start:%Y-%m}.nc"
    if not path.exists():
        request = dict(
            product_type=["reanalysis"],
            variable=VARIABLES,
            area=AREA,
            year=[str(start.year)],
            month=[f"{start.month:02d}"],
            day=[f"{d:02d}" for d in range(1, start.days_in_month + 1)],
            time=[f"{h:02d}:00" for h in range(24)],
            data_format="netcdf",
            download_format="zip",
        )
        logging.info("Retrieving %s", path.stem)
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            download = Path(tmp) / "response.bin"
            client().retrieve(SOURCE, request, str(download))
            data = reduce_month(read_download(download), start)
            if not (
                np.array_equal(data.latitude, np.arange(-10, -26.25, -0.25))
                and np.array_equal(data.longitude, np.arange(43, 51.25, 0.25))
            ):
                raise ValueError("Unexpected ERA5 Madagascar grid")
            atomic_nc(data, path, compress=True)
    with xr.open_dataset(path) as ds:
        if (
            ds.attrs.get("recipe") != RECIPE
            or ds.attrs.get("source") != SOURCE
            or not ds.indexes["time"].equals(
                pd.date_range(start, periods=start.days_in_month)
            )
        ):
            raise ValueError(f"Invalid ERA5 checkpoint {path.name}")
        return ds.load()


def noon_inputs(previous, current):
    """Shift the 10–23 UTC rain totals forward by one day, including New Year."""
    prior = xr.concat(
        [previous.late.isel(time=[-1]), current.late.isel(time=slice(None, -1))],
        dim="time",
        join="exact",
    )
    prior = prior.assign_coords(time=prior.time.values + DAY)
    prior, early = xr.align(prior, current.early, join="exact")
    weather = current[["tas", "hurs", "wind"]].assign(pr=prior + early)
    for key, unit in UNITS.items():
        weather[key].attrs = {"units": unit}
    weather.attrs.update(sampling="noon", rain_end_utc="09:00")
    return weather


def reconstruct(directory, month):
    """One continuous recursion. Exclude the entire spin-up year from the quantiles."""
    previous = month(pd.Timestamp("1989-12-01"))
    seed = None
    for year in range(1990, 2021):
        logging.info("Calculating ERA5 FWI for %s", year)
        current = xr.concat(
            [month(pd.Timestamp(year, m, 1)) for m in range(1, 13)],
            dim="time",
            join="exact",
        )
        weather = noon_inputs(previous, current)
        if seed is None:
            seed = initial_codes(weather.tas.isel(time=0, drop=True))
        result = calculate(weather, seed)
        if not np.isfinite(result.fwi).all():
            raise ValueError(f"Incomplete ERA5 FWI in {year}")
        seed = result[list(CODES)].isel(time=-1, drop=True).load()
        previous = current
        if year > 1990:
            result.attrs.update(
                method=METHOD,
                weather_source=SOURCE,
                recipe=RECIPE,
                initialization="continuous from 1990-01-01",
            )
            atomic_nc(
                result[["fwi"]], directory / f"fwi_components_{year}.nc", compress=True
            )


def run(root=ROOT, install=False):
    directory = root / RECIPE
    target = root / "thresholds.nc"
    if install and os.path.lexists(target):
        raise FileExistsError(f"Existing reference preserved at {target}")
    directory.mkdir(parents=True, exist_ok=True)
    connection = None

    def client():
        nonlocal connection
        if connection is None:
            import cdsapi

            connection = cdsapi.Client(timeout=120, retry_max=3)
        return connection

    def month(start):
        return get_month(directory, start, client)

    # Finish the resumable downloads before the continuous calculation.
    for start in pd.date_range("1989-12-01", "2020-12-01", freq="MS"):
        month(start)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        annual = Path(tmp)
        reconstruct(annual, month)
        candidate = annual / "reference.nc"
        build(annual, candidate)
        with xr.open_dataset(candidate) as ref:
            result = ref.load()
        result.attrs.update(
            weather_source=SOURCE,
            recipe=RECIPE,
            spinup_year=1990,
            rain_end_utc="09:00",
            sampling="noon",
        )
        valid = (result.threshold.diff("percentile") > 0).all("percentile")
        coverage = valid.mean(("latitude", "longitude")) * 100
        logging.info(
            "Usable native grid including ocean by month (%%): %s",
            coverage.values.round(1),
        )
        if not (coverage > 0).all():
            raise ValueError("A reference month has no usable thresholds")
        output = directory / "reference.nc"
        atomic_nc(result, output)
        if install:
            # Same filesystem. A concurrent installation cannot be overwritten.
            os.link(output, target)
            output = target
        logging.info("Reference saved to %s", output)
        return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--install", action="store_true", help="Create thresholds.nc only if absent"
    )
    logging.basicConfig(level=logging.INFO)
    with writer_lock(ROOT / RECIPE):
        run(install=parser.parse_args().install)
