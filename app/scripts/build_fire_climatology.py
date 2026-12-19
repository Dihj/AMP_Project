import argparse
import glob
import logging
import os
import sys

import pandas as pd
import xarray as xr

from app.core.fire_state_io import save_climatology  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("build_fire_climatology")


def load_archive(archive_path):

    if os.path.isdir(archive_path) or "*" in archive_path:
        pattern = os.path.join(archive_path, "*.nc") if os.path.isdir(archive_path) else archive_path
        files = sorted(glob.glob(pattern))
        if not files:
            raise FileNotFoundError(f"No archive files matched '{pattern}'.")
        logger.info(f"Opening {len(files)} archive file(s) via open_mfdataset.")
        ds = xr.open_mfdataset(files, combine="by_coords")
    else:
        if not os.path.exists(archive_path):
            raise FileNotFoundError(f"Archive file not found: '{archive_path}'.")
        ds = xr.open_dataset(archive_path)

    required = ["tas", "pr", "hurs", "wind"]
    missing = [v for v in required if v not in ds]
    if missing:
        raise KeyError(
            f"Historical archive '{archive_path}' is missing required "
            f"variable(s) {missing}. Expected: tas (degC), pr (mm), "
            "hurs (%), wind (m/s), all on (time, latitude, longitude)."
        )
    return ds


def run_sequential_cffdrs(ds, start_year, end_year, output=None):
    from pathlib import Path

    from app.core.indices import CODES, calculate, initial_codes
    from app.core.products import METHOD, atomic_nc

    expected = pd.date_range(f"{start_year}-01-01", f"{end_year}-12-31")
    if not ds.sel(time=slice(expected[0], expected[-1])).indexes["time"].equals(expected):
        raise ValueError("Daily archive has gaps or duplicates")
    seed = initial_codes(ds.tas.isel(time=0, drop=True).load())
    years = []
    for year in range(start_year, end_year + 1):
        out = calculate(ds.sel(time=str(year)).load(), seed)
        seed = out[list(CODES)].isel(time=-1, drop=True)
        out.attrs.update(method=METHOD, initialization=f"continuous from January {start_year}")
        if output:
            atomic_nc(out, Path(output) / f"fwi_components_{year}.nc")
        years.append(out[list(CODES)])
    codes = xr.concat(years, "time")
    return tuple(codes[k] for k in CODES)


def build_doy_climatology(all_ffmc, all_dmc, all_dc):
    """Group on a leap-year template so March through December stay aligned."""

    def aggregate(da):
        days = pd.to_datetime(da.time.dt.strftime("2000-%m-%d").values).day_of_year
        return da.assign_coords(dayofyear=("time", days)).groupby("dayofyear").mean("time")

    return tuple(aggregate(a) for a in (all_ffmc, all_dmc, all_dc))


def main():
    parser = argparse.ArgumentParser(
        description="Build day-of-year FFMC/DMC/DC climatology from a historical weather archive."
    )
    parser.add_argument(
        "--archive", type=str, required=True, help="Path (or glob) to the historical daily weather archive."
    )
    parser.add_argument("--start-year", type=int, default=1981)
    parser.add_argument("--end-year", type=int, default=2020)
    parser.add_argument("--output", help="Directory for continuous FWI component years")
    args = parser.parse_args()

    try:
        ds = load_archive(args.archive)
        all_ffmc, all_dmc, all_dc = run_sequential_cffdrs(ds, args.start_year, args.end_year, args.output)
        ffmc_clim, dmc_clim, dc_clim = build_doy_climatology(all_ffmc, all_dmc, all_dc)
        save_climatology(
            ffmc_clim,
            dmc_clim,
            dc_clim,
            period_label=f"{args.start_year}-{args.end_year}",
        )
        logger.info("Fire-code climatology build complete.")
    except Exception:
        logger.error("Fire-code climatology build FAILED.", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
