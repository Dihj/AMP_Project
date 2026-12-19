"""Legacy 2024 association check only. No assumption of clear-sky non-events."""

import argparse
import json

import numpy as np
import pandas as pd
import xarray as xr

from app.api.aifs_frcst import land_grid
from app.core.products import DATA
from app.scripts.validate_occurrence import scores


def records(path, year):
    # Stream the pretty-printed regional export, one object at a time.
    with path.open() as file:
        text = ""
        for line in file:
            if line.strip() == "{":
                text = line
            elif line.strip().startswith("}"):
                if f'"acq_date": "{year}-' in text:
                    row = json.loads(text + "}")
                    if str(row["type"]) == "0":
                        yield (
                            row["latitude"],
                            row["longitude"],
                            row["acq_date"],
                            str(row["acq_time"]).zfill(4),
                        )
                text = ""
            else:
                text += line


def compare(year):
    rows = list(records(DATA / "netcdf/climatology/fire_daily_2001_2025.json", year))
    df = pd.DataFrame(rows, columns=["lat", "lon", "date", "hour"])
    if df.empty:
        raise ValueError("No detections found. Verify export format and year.")
    # Attribute detections to the preceding local noon.
    df["day"] = (
        pd.to_datetime(df.date + df.hour, format="%Y-%m-%d%H%M") - pd.Timedelta(hours=9)
    ).dt.normalize()
    ds = xr.load_dataset(DATA / f"fwi/yearly/fwi_components_{year}.nc")
    y, x = ds.latitude, ds.longitude
    land = land_grid().astype(float).interp(latitude=y, longitude=x, method="nearest").values == 1
    events = np.zeros(ds.fwi.shape, bool)
    t = ds.indexes["time"].get_indexer(df.day)
    i = ds.indexes["latitude"].get_indexer(df.lat, method="nearest", tolerance=abs(float(y[1] - y[0])) / 2)
    j = ds.indexes["longitude"].get_indexer(df.lon, method="nearest", tolerance=abs(float(x[1] - x[0])) / 2)
    keep = (t >= 0) & (i >= 0) & (j >= 0)
    events[t[keep], i[keep], j[keep]] = True
    # Final date lacks the next January morning in a one-year detection subset.
    land_days = land & np.isfinite(ds.fwi.values)
    land_days[-1] = False
    groups = {}
    for label, months in [("rainy", [1, 2, 12]), ("dry", [8, 9, 10]), ("year", list(range(1, 13)))]:
        valid = land_days & ds.time.dt.month.isin(months).values[:, None, None]
        groups[label] = scores(events[valid], ds.fwi.values[valid], 21.3)
    daily = (events & land_days).sum(axis=(1, 2))
    groups["peak"] = dict(date=str(ds.indexes["time"][daily.argmax()].date()), cells=int(daily.max()))
    peak = daily.argmax()
    groups["peak"].update(scores(events[peak][land_days[peak]], ds.fwi.values[peak][land_days[peak]], 21.3))
    return groups


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("year", type=int)
    print(json.dumps(compare(parser.parse_args().year), indent=2))
