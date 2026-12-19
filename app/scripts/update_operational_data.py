"""Only the scheduler publishes. HTTP workers read a single immutable snapshot."""

import argparse
import logging
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import xarray as xr

from app.api.aifs_frcst import Archive
from app.api.fire_indices import compute_fire_indices
from app.api.ndvi import download_and_save_ndvi
from app.core.lai import download_modis_lai
from app.core.products import METHOD, ROOT, STATE, writer_lock
from app.core.weather import DAY
from app.core.vod import ingest_latest
from app.scripts.update_fire_state import update_state_for_date


def resolve_thresholds(explicit, directory=ROOT):
    """Keep absolute FWI available even when an optional reference is incompatible."""
    path = Path(explicit) if explicit else directory / "thresholds.nc"
    try:
        with xr.open_dataset(path) as ref:
            if ref.attrs.get("method") == METHOD and ref.attrs.get("experimental") == 0:
                return path
    except (OSError, ValueError):
        pass
    logging.warning("Relative FWI unavailable: missing or incompatible v3 reference")
    return None


def check_product_mode(path, replay):
    if path.exists():
        with xr.open_dataset(path) as ds:
            mode = "replay" if replay else "operational"
            if ds.attrs.get("method") != METHOD or ds.attrs.get("publication") != mode:
                raise ValueError(
                    "Use a separate AMP_PRODUCT_DIR for this publication mode"
                )


def check_state_request(start, path=STATE):
    """Validate the initialization mode before downloading forecasts."""
    if start is None and not path.is_file():
        raise ValueError(
            f"No v3 state at {path}. Check the service data path and permissions. "
            "For the first run, use python -m app.scripts.update_fire_state --start YYYY-MM-DD "
            "with a continuous AIFS history, then start the daily refresh."
        )
    if start is not None and path.exists():
        raise ValueError(f"State already exists at {path}. Resume without --start.")


def refresh_smos():
    """Bound satellite acquisition time and isolate native file readers from the publisher."""
    if os.getenv("AMP_SMOS_DOWNLOAD") != "1":
        return
    try:
        command = [sys.executable, "-m", "app.scripts.download_smos"]
        if os.getenv("AMP_SMOS_PREPARE") == "1":
            command.append("--prepare")
        subprocess.run(
            command,
            check=True,
            timeout=600,
            stdin=subprocess.DEVNULL,
        )
    except (subprocess.SubprocessError, OSError):
        logging.warning(
            "Raw SMOS refresh failed or timed out. Continuing with the reviewed VOD cache."
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--archive", help="Offline directory of regional AIFS Zarr runs"
    )
    parser.add_argument(
        "--init",
        help="Explicit archived cycle (UTC), use a separate AMP_PRODUCT_DIR for replay",
    )
    parser.add_argument("--start", help="First day for new state reconstruction only")
    parser.add_argument("--thresholds", default=os.getenv("AMP_THRESHOLDS"))
    parser.add_argument("--local-ndvi", action="store_true")
    parser.add_argument("--local-lai", action="store_true")
    args = parser.parse_args()
    if args.init and not args.archive:
        parser.error("--init requires an offline archive and separate staging root")
    with writer_lock(ROOT / "refresh"):
        check_product_mode(ROOT / "forecast.nc", bool(args.init))
        check_state_request(args.start)
        thresholds = resolve_thresholds(args.thresholds)
        archive = Archive(args.archive)
        noon, calendar = archive.forecast(args.init)
        first = pd.Timestamp(noon.time.values[0])
        if (
            not args.init
            and first.date() != pd.Timestamp.now("Indian/Antananarivo").date()
        ):
            raise ValueError(
                "Latest AIFS cycle does not cover the current local forecast start"
            )
        update_state_for_date(first - DAY, start=args.start, archive=archive)
        if not args.archive:
            refresh_smos()
        if not args.local_lai and not args.archive:
            try:
                download_modis_lai(pd.Timestamp(noon.attrs["current_init_utc"]), noon)
            except Exception:
                logging.warning("MODIS LAI refresh failed. Checking dated LAI cache.")
        if not args.local_ndvi and not args.archive:
            try:
                download_and_save_ndvi(noon.attrs["current_init_utc"])
            except Exception:
                logging.warning("NDVI refresh failed. Checking available composites")
        upstream = os.getenv("AMP_VOD_INPUT")
        if upstream and not args.init:
            try:
                ingest_latest(
                    upstream,
                    os.environ["AMP_VOD_REVIEW"],
                    float(os.environ["AMP_VOD_MAX_AGE_HOURS"]),
                )
                logging.info("Reviewed VOD composite accepted")
            except Exception:
                logging.warning(
                    "VOD input unavailable or rejected. Checking earlier eligible composites."
                )
        issue = (
            pd.Timestamp.now("UTC")
            if not args.init
            else pd.Timestamp(noon.current_init_utc).tz_localize("UTC")
        )
        compute_fire_indices(
            persist=True,
            inputs=(noon, calendar),
            thresholds=thresholds,
            issued=issue,
            archive_issue=not args.init,
        )
        logging.info(
            "Published method=%s issue=%s dates=%s..%s state=%s cycle=%s",
            METHOD,
            issue,
            first.date(),
            pd.Timestamp(noon.time.values[-1]).date(),
            (first - DAY).date(),
            noon.current_init_utc,
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
