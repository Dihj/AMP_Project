"""Acquire regional CDS satellite LAI independently of the time-critical forecast job."""

import argparse
import calendar
import shutil
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import xarray as xr

from app.api.aifs_frcst import land_grid
from app.core.lai import CDS, DIRECTORY, grid_lai
from app.core.products import atomic_nc, writer_lock

COLLECTION = "satellite-lai-fapar"
CHOICE = dict(
    variable="lai",
    satellite="sentinel_3",
    sensor="olci_and_slstr",
    horizontal_resolution="300m",
    product_version="v4_1",
)


def latest_date():
    uri = f"https://cds.climate.copernicus.eu/api/catalogue/v1/collections/{COLLECTION}"
    response = requests.get(uri, timeout=30)
    response.raise_for_status()
    link = next(x["href"] for x in response.json()["links"] if x["rel"] == "constraints")
    listing = requests.get(link, timeout=30)
    listing.raise_for_status()
    dates = []
    for rule in listing.json():
        if all(v in rule[k] for k, v in CHOICE.items()):
            for y in rule["year"]:
                for m in rule["month"]:
                    for d in rule["nominal_day"]:
                        if int(d) <= calendar.monthrange(int(y), int(m))[1]:
                            dates.append(pd.Timestamp(int(y), int(m), int(d)))
    today = pd.Timestamp.now("UTC").tz_localize(None).normalize()
    return max(d for d in dates if d < today)


def process(path, date, grid):
    with xr.open_dataset(path, mask_and_scale=False) as ds:
        if (
            ds.product_version != "V4.1.0"
            or ds.time_coverage_end[:10] != str(date.date())
            or ds.sizes["time"] != 1
        ):
            raise ValueError("Unexpected CDS LAI version or date")
        raw = ds.LAI.transpose("time", "lat", "lon")[0]
        if (
            raw.units != "m2.m-2"
            or not np.isclose(raw.scale_factor * 65534, 10, atol=0.001)
            or raw.add_offset != 0
        ):
            raise ValueError("Unexpected physical LAI scale")
        flag = ds.retrieval_flag.transpose("time", "lat", "lon")[0]
        if list(flag.flag_masks[:9]) != [1, 64, 128, 256, 512, 1024, 2048, 4096, 8192]:
            raise ValueError("Unknown retrieval flags")
        # Inspect native uint32 bits before any CF floating-point conversion.
        ok = (raw.values != raw.attrs["_FillValue"]) & ((flag.values & 12225) == 0)
        values = np.where(ok, raw.values * raw.scale_factor, np.nan)
        out = grid_lai(values, ds.lat.values, ds.lon.values, grid)
        out.attrs.update(
            period_end=str(date.date()),
            source=CDS,
            reference_max=10.0,
            period_start=ds.time_coverage_start[:10],
            creation_date=ds.date_created,
            available_utc=str(pd.Timestamp.now("UTC").tz_localize(None)),
        )
    return out


def download(date, archive=None):
    path = DIRECTORY / f"{date.date()}-cds-v41.nc"
    if path.exists():
        return path
    with tempfile.TemporaryDirectory() as tmp:
        if archive is None:
            import cdsapi

            archive = Path(tmp) / "download.zip"
            request = {k: [v] for k, v in CHOICE.items()}
            request.update(
                year=[date.strftime("%Y")],
                month=[date.strftime("%m")],
                nominal_day=[date.strftime("%d")],
                area=[-10, 43, -26, 51],
            )
            cdsapi.Client(timeout=60, retry_max=3).retrieve(COLLECTION, request, str(archive))
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as z:
                (member,) = [n for n in z.namelist() if n.endswith(".nc")]
                with z.open(member) as src, (Path(tmp) / "subset.nc").open("wb") as dest:
                    shutil.copyfileobj(src, dest)
            archive = Path(tmp) / "subset.nc"
        atomic_nc(process(archive, date, land_grid()), path)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=pd.Timestamp)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if args.archive and args.date is None:
        parser.error("--archive requires --date")
    with writer_lock(DIRECTORY / "cds"):
        print(download(args.date or latest_date(), args.archive))
