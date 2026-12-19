"""Descriptive statistics for a published or replayed first-day gridded forecast."""

import argparse
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import xarray as xr

from app.api.forecast import selection
from app.core.danger import SCALES
from app.core.products import DATA


def metrics(values, mask, name):
    x = values[mask & np.isfinite(values)]
    row = dict(n=len(x), missing_pct=100 * (1 - len(x) / mask.sum()) if mask.any() else None)
    if x.size:
        row.update(mean=x.mean(), minimum=x.min(), maximum=x.max())
        row.update(zip(["p05", "median", "p90", "p95", "p99"], np.percentile(x, [5, 50, 90, 95, 99])))
        if name in SCALES:
            levels = SCALES[name]["levels"]
            counts = np.histogram(x, bins=[*levels, np.inf])[0]
            row.update({f"class{i}_pct": 100 * n / x.size for i, n in enumerate(counts)})
    return row


def report(path, label):
    ds = xr.load_dataset(path).isel(time=0)
    administrative = gpd.read_file(DATA / "shapefile/districtMdg.shp").to_crs(4326)
    masks = {"Madagascar": np.isfinite(ds.fwi.values)}
    for row in administrative.itertuples():
        mask = selection(ds, None, None, row.geometry.__geo_interface__)
        masks["District " + row.ADM2_EN] = mask
        province = "Province " + row.OLD_PROVIN
        masks[province] = masks.get(province, False) | mask
    records = []
    for area, mask in masks.items():
        for key in ds.data_vars:
            if area != "Madagascar" and key not in SCALES:
                continue
            if ds[key].dims != ("latitude", "longitude"):
                continue
            records.append(dict(case=label, area=area, variable=key, **metrics(ds[key].values, mask, key)))
    return pd.DataFrame(records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("cases", nargs="+", help="label=forecast.nc")
    args = parser.parse_args()
    parts = []
    for pair in args.cases:
        label, path = pair.split("=", 1)
        parts.append(report(path, label))
    pd.concat(parts).to_csv(args.output, index=False, float_format="%.6g")
