"""Monthly grid-cell thresholds from complete, consecutive annual FWI files."""

import argparse
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from app.core.products import METHOD, atomic_nc


def build(directory, output, experimental=False):
    paths = sorted(Path(directory).glob("fwi_components_*.nc"))
    if len(paths) < 20:
        raise ValueError("Require at least 20 complete years")
    years = []
    fields = []
    for path in paths:
        with xr.open_dataset(path) as ds:
            year = int(path.stem.split("_")[-1])
            expected = pd.date_range(f"{year}-01-01", f"{year}-12-31")
            if not expected.equals(ds.indexes["time"]) or (years and year != years[-1] + 1):
                raise ValueError(f"Non-contiguous daily archive at {path}")
            if not experimental and ds.attrs.get("method") != METHOD:
                raise ValueError(
                    f"Unverified historical method in {path.name}. "
                    "Use continuous noon FWI or reconstruct a separate reference with "
                    "python -m app.scripts.build_era5_reference. "
                    "The --experimental option is for diagnostics only."
                )
            years.append(year)
            fields.append(ds.fwi.transpose("time", "latitude", "longitude").load().astype("float32"))
    all_days = xr.concat(fields, dim="time", join="exact")
    months = []
    for month in range(1, 13):
        x = all_days.isel(time=all_days.time.dt.month == month)
        x = x.where(np.isfinite(x) & (x >= 0))
        count = x.count("time")
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", "All-NaN slice encountered")
            q = x.quantile([0.90, 0.95, 0.99], "time", method="linear").rename(quantile="percentile")
        ok = (count >= 0.9 * len(x.time)) & (count >= 500)
        months.append(xr.Dataset({"threshold": q.where(ok), "count": count}).expand_dims(month=[month]))
    ds = xr.concat(months, dim="month")
    ds.attrs.update(
        start_year=years[0],
        end_year=years[-1],
        experimental=int(experimental),
        method="legacy_unverified" if experimental else METHOD,
        reference="grid cell, calendar month, linear empirical quantile",
    )
    atomic_nc(ds, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    parser.add_argument("output")
    parser.add_argument("--experimental", action="store_true")
    build(**vars(parser.parse_args()))
