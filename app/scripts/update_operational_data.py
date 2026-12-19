"""Only the scheduler publishes. HTTP workers read a single immutable snapshot."""

import argparse
import logging
import os
import shutil

import pandas as pd

from app.api.aifs_frcst import Archive
from app.api.fire_indices import compute_fire_indices
from app.api.ndvi import download_and_save_ndvi
from app.core.lai import download_modis_lai
from app.core.products import PRODUCT, ROOT, writer_lock
from app.core.weather import DAY
from app.scripts.update_fire_state import update_state_for_date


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
        compute_fire_indices(persist=True, inputs=(noon, calendar), thresholds=args.thresholds)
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
