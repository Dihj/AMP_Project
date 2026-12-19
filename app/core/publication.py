"""Checks on the serialized product before swapping the reader-visible file."""

import numpy as np
import pandas as pd
import xarray as xr

from app.core.classic import REFERENCE
from app.core.fopi import FORMULATION, fopi_vod
from app.core.products import METHOD, atomic_nc
from app.core.vod import utc
from app.core.weather import DAY, NAMES, first_day


def validate_product(ds, land):
    if (
        ds.attrs.get("method") != METHOD
        or ds.cffdrs_commit != REFERENCE
        or ds.fopi_method != FORMULATION
    ):
        raise ValueError("Unexpected model version")
    init = pd.Timestamp(ds.aifs_init_time)
    start = first_day(init)
    if not ds.indexes["time"].equals(pd.date_range(start, periods=4)):
        raise ValueError("Invalid four-day horizon")
    if pd.Timestamp(ds.fire_state_signature) != start - DAY or utc(
        ds.issued_utc
    ) < init.tz_localize("UTC"):
        raise ValueError("Inconsistent cycle, issue or moisture-state date")
    xr.align(land, ds, join="exact")
    if not land.any():
        raise ValueError("Empty land mask")
    for key in ("ffmc", "dmc", "dc", "isi", "bui", "fwi", *NAMES, *NAMES.values()):
        field = ds[key]
        if (
            field.dims != ("time", "latitude", "longitude")
            or (land & ~np.isfinite(field)).any()
        ):
            raise ValueError(f"Incomplete {key} over land")
        if key not in ("tas", NAMES["tas"]) and (land & (field < 0)).any():
            raise ValueError(f"Negative {key}")
    if (
        (ds.ffmc > 101).any()
        or (ds.hurs > 100).any()
        or (ds.fwi.notnull() & ~land).any()
    ):
        raise ValueError("Invalid moisture or land mask")
    if "relatif" in ds and (
        ds.attrs.get("reference_method") != METHOD
        or not (ds.relatif.isnull() | ds.relatif.isin([0, 1, 2, 3])).all()
    ):
        raise ValueError("Invalid reference classes")
    if ds.vod_status == "available":
        if "vod_coastal_estimate" in ds:
            flag = ds.vod_coastal_estimate
            if (
                flag.dims != land.dims
                or not flag.isin([0, 1]).all()
                or int(flag.sum()) != ds.attrs.get("vod_coastal_cells")
                or ((flag == 1) & (~land | ds.vod.isnull())).any()
                or (ds.vod.notnull() & ~land).any()
            ):
                raise ValueError("Invalid coastal VOD coverage")
        if (
            not np.isfinite(ds.vod_max_age_hours)
            or ds.vod_max_age_hours <= 0
            or utc(ds.vod_issue_utc) != utc(ds.issued_utc)
            or not utc(ds.vod_start_utc)
            <= utc(ds.vod_end_utc)
            <= utc(ds.vod_available_utc)
            <= utc(ds.vod_ingested_utc)
            <= utc(ds.issued_utc)
            or (utc(ds.issued_utc) - utc(ds.vod_end_utc)).total_seconds() / 3600
            > ds.vod_max_age_hours
            or not np.isfinite(ds.fopi).any()
        ):
            raise ValueError("VOD timing or coverage failure")
        xr.testing.assert_allclose(
            ds.fopi, fopi_vod(ds.fwi, ds.vod), atol=1e-14, rtol=0
        )
    elif ds.fopi.notnull().any():
        raise ValueError("Unexpected FOPI without valid VOD")


def publish(ds, path, *, archive_issue):
    from app.api.aifs_frcst import land_grid

    if path.exists():
        with xr.open_dataset(path) as old:
            if old.attrs.get("method") != METHOD or pd.Timestamp(
                old.aifs_init_time
            ) > pd.Timestamp(ds.aifs_init_time):
                raise ValueError("Refusing to replace incompatible or newer forecast")
            if old.attrs.get("publication") != (
                "operational" if archive_issue else "replay"
            ):
                raise ValueError("Replay requires a separate staging root")
            if utc(ds.issued_utc) < utc(old.issued_utc):
                raise ValueError("Refusing to regress forecast issue time")
    ds.attrs["publication"] = "operational" if archive_issue else "replay"
    retain = None
    if archive_issue:
        stamp = utc(ds.issued_utc)
        if (
            stamp.tz_convert("Indian/Antananarivo").date()
            != ds.indexes["time"][0].date()
        ):
            raise ValueError("Issue crossed a local day boundary")
        retain = path.parent / "issued" / stamp.strftime("%Y%m%dT%H%M%S%fZ.nc")
    atomic_nc(
        ds,
        path,
        validate=lambda reopened: validate_product(reopened.load(), land_grid()),
        retain=retain,
    )
