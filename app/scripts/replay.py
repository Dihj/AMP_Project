"""Recompute daily diagnostics without modifying the operational chain."""

import argparse

import pandas as pd

from app.api.aifs_frcst import Archive
from app.core.indices import CODES, calculate, initial_codes


def replay(archive, start, end):
    seed = None
    for day in pd.date_range(start, end):
        weather = archive.historical(day)
        if seed is None:
            seed = initial_codes(weather.tas[0])
        result = calculate(weather, seed)
        seed = result[list(CODES)].isel(time=0, drop=True)
        yield dict(
            date=day.date(),
            **{k: float(field.median()) for k, field in dict(**weather, **result).items()},
            fwi_max=float(result.fwi.max()),
            fwi_high_pct=100 * int((result.fwi >= 21.3).sum()) / int(result.fwi.count()),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("start")
    parser.add_argument("end")
    parser.add_argument("output")
    parser.add_argument("--archive")
    args = parser.parse_args()
    pd.DataFrame(replay(Archive(args.archive), args.start, args.end)).to_csv(
        args.output, index=False, float_format="%.6g"
    )
