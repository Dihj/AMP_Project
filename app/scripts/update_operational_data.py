"""Only the scheduler publishes. HTTP workers read a single immutable snapshot."""

import argparse
import logging
import os
import shutil
from pathlib import Path

import pandas as pd
import xarray as xr

from app.api.aifs_frcst import Archive
from app.api.fire_indices import compute_fire_indices
from app.api.ndvi import download_and_save_ndvi
from app.core.lai import download_modis_lai
from app.core.products import METHOD, PRODUCT, ROOT, STATE, writer_lock
from app.core.weather import DAY
from app.scripts.update_fire_state import update_state_for_date


def resolve_thresholds(explicit, directory=ROOT):
    """Discover only compatible production references. Legacy replay requires an explicit path."""
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise FileNotFoundError(f"Configured AMP thresholds missing: {path}")
        return path
    path = directory / "thresholds.nc"
    if not path.exists():
        logging.warning("Relative FWI disabled: no production reference at %s", path)
        return None
    with xr.open_dataset(path) as ref:
        if ref.attrs.get("method") != METHOD or ref.attrs.get("experimental") != 0:
            logging.warning("Relative FWI disabled: unverified reference at %s", path)
            return None
    return path


def check_state_request(start, path=STATE):
    """Validate the initialization mode before downloading forecasts."""
    if start is None and not path.is_file():
        raise ValueError(
            f"No v2 state at {path}. Check the service data path and permissions. "
            "For the first run, use python -m app.scripts.update_fire_state --start YYYY-MM-DD "
            "with a continuous AIFS history, then start the daily refresh."
        )
    if start is not None and path.exists():
        raise ValueError(f"State already exists at {path}. Resume without --start.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", help="Offline directory of regional AIFS Zarr runs")
    parser.add_argument(
        "--init", help="Explicit archived cycle (UTC), use a separate AMP_PRODUCT_DIR for replay"
    )
    parser.add_argument("--start", help="First day for new state reconstruction only")
    parser.add_argument("--thresholds", default=os.getenv("AMP_THRESHOLDS"))
    parser.add_argument("--local-ndvi", action="store_true")
    parser.add_argument("--local-lai", action="store_true")
    args = parser.parse_args()
    with writer_lock(ROOT / "refresh"):
        check_state_request(args.start)
        thresholds = resolve_thresholds(args.thresholds)
        archive = Archive(args.archive)
        noon, calendar = archive.forecast(args.init)
        first = pd.Timestamp(noon.time.values[0])
        if not args.init and first.date() != pd.Timestamp.now("Indian/Antananarivo").date():
            raise ValueError("Latest AIFS cycle does not cover the current local forecast start")
        update_state_for_date(first - DAY, start=args.start, archive=archive)
        if not args.local_lai and not args.archive:
            try:
                download_modis_lai(pd.Timestamp(noon.attrs["current_init_utc"]), noon)
            except Exception:
                logging.exception("MODIS LAI refresh failed. Checking dated LAI cache.")
        if not args.local_ndvi:
            try:
                download_and_save_ndvi(noon.attrs["current_init_utc"])
            except Exception:
                logging.exception("NDVI refresh failed. Checking available composites")
        compute_fire_indices(persist=True, inputs=(noon, calendar), thresholds=thresholds)
        if not args.init:
            # Preserve actual releases for calibration. Never include retrospective runs.
            issued = pd.Timestamp.now("UTC").strftime("%Y%m%dT%H%M%S%fZ")
            folder = ROOT / "issued"
            folder.mkdir(exist_ok=True)
            staging = folder / f"{issued}.tmp"
            shutil.copyfile(PRODUCT, staging)
            staging.rename(folder / f"{issued}.nc")
        logging.info("Published %s", noon.attrs)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
