"""Admission of independently reviewed, preprocessed VOD. No raw SMOS decoder."""

import hashlib
import json
import logging
import os
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr
from scipy.ndimage import label

from app.core.fopi import FORMULATION, fopi_vod
from app.core.products import ROOT, atomic_nc

SOURCE = "ESA SMOS 2LSM"
SMOS_PROFILE = "MIR_SMUDP2-700-MDG-bin-v1"
COAST_METHOD = "nearest-with-coastal-bilinear-v1"
PROFILE = ("source", "processing_version", "qa_method", "window_method")
PUBLIC = (
    "vod_status",
    "vod_source",
    "vod_start_utc",
    "vod_end_utc",
    "vod_available_utc",
    "vod_ingested_utc",
    "vod_age_hours",
    "vod_coverage_pct",
    "vod_processing_version",
    "vod_issue_utc",
    "vod_max_age_hours",
    "vod_observation_id",
    "vod_alignment",
    "vod_coastal_cells",
)


def utc(value):
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError("Require a timestamp with UTC offset")
    return stamp.tz_convert("UTC")


def screened(ds):
    """An upstream adapter must supply documented physical VOD and a retrieval mask."""
    if ds.attrs.get("processing_version") == "diagnostic-only":
        raise ValueError("Diagnostic swaths cannot enter the VOD cache")
    if ds.attrs.get("source") != SOURCE or any(
        not str(ds.attrs.get(k, "")).strip() for k in (*PROFILE, "observation_id")
    ):
        raise ValueError("Missing VOD provenance")
    if (
        ds.vod.attrs.get("units") != "1"
        or ds.vod.dims != ("latitude", "longitude")
        or ds.qa_pass.dims != ds.vod.dims
    ):
        raise ValueError("Invalid VOD schema")
    for key in ds.vod.dims:
        axis = ds[key].values
        if (
            len(axis) < 2
            or not np.isfinite(axis).all()
            or axis[0] == axis[1]
            or not np.allclose(
                np.diff(axis), np.sign(axis[1] - axis[0]) * 0.5, rtol=0, atol=1e-7
            )
        ):
            raise ValueError("Expected a regular 0.5 degree VOD grid")
    if not ds.qa_pass.isin([0, 1]).all():
        raise ValueError("Invalid VOD QA mask")
    if ds.processing_version == SMOS_PROFILE:
        window_end = pd.Timestamp(ds.window_end_date, tz="UTC") + pd.Timedelta(days=1)
        if not (
            window_end - pd.Timedelta(days=10)
            <= utc(ds.start_utc)
            <= utc(ds.end_utc)
            < window_end
            <= utc(ds.available_utc)
            and utc(ds.end_utc) <= utc(ds.received_utc) <= utc(ds.available_utc)
            and hashlib.sha256(ds.granules.encode()).hexdigest() == ds.observation_id
        ):
            raise ValueError("Invalid SMOS window, receipt or manifest")
        if ds.last_obs_unix.dims != ds.vod.dims or ds.days_used.dims != ds.vod.dims:
            raise ValueError("Missing SMOS spatial support")
        supported = (
            (ds.last_obs_unix >= utc(ds.start_utc).timestamp())
            & (ds.last_obs_unix <= utc(ds.end_utc).timestamp())
            & ds.days_used.isin(range(1, 11))
        )
        if not (supported == (ds.qa_pass == 1)).all():
            raise ValueError("Invalid SMOS observation support")
    return ds.vod.where((ds.qa_pass == 1) & (ds.vod >= 0) & (ds.vod <= 1))


def ingest_latest(path, review_path, max_age, *, directory=None):
    """Admit a reviewed upstream composite and record actual local receipt.

    Called under the publisher lock before issue. Keep the first receipt for
    identical files, even if a later refresh reads the upstream file again.
    """
    folder = ROOT / "vod" if directory is None else Path(directory)
    review = json.loads(Path(review_path).read_text())
    if (
        review.get("formulation") != FORMULATION
        or not review.get("case_sha256")
        or not np.isfinite(max_age)
        or max_age <= 0
    ):
        raise ValueError("Invalid VOD review or maximum age")
    with xr.open_dataset(path) as src:
        if any(src.attrs.get(k) != review.get(k) for k in PROFILE):
            raise ValueError("Unreviewed VOD processing")
        if not screened(src).notnull().any():
            raise ValueError("No eligible VOD observations")
        keys = ["vod", "qa_pass"]
        if src.processing_version == SMOS_PROFILE:
            keys += ["last_obs_unix", "days_used"]
        ds = src[keys].reset_coords(drop=True).load()
        attrs = {key: str(src.attrs[key]) for key in (*PROFILE, "observation_id")}
        if src.processing_version == SMOS_PROFILE:
            attrs.update(
                {
                    key: str(src.attrs[key])
                    for key in ("granules", "window_end_date", "received_utc")
                }
            )
        start, end, available = (
            utc(src.attrs[key]) for key in ("start_utc", "end_utc", "available_utc")
        )
    now = pd.Timestamp.now("UTC")
    if not start <= end <= available <= now:
        raise ValueError("Invalid VOD observation or availability dates")
    if (now - end).total_seconds() > max_age * 3600:
        raise ValueError("VOD exceeds the approved age")
    ds.attrs = dict(
        attrs,
        start_utc=start.isoformat(),
        end_utc=end.isoformat(),
        available_utc=available.isoformat(),
        ingested_utc=now.isoformat(),
    )
    # A corrected composite with the same nominal period has its own receipt.
    digest = hashlib.sha256(
        json.dumps(
            dict(
                attrs,
                start=start.isoformat(),
                end=end.isoformat(),
                available=available.isoformat(),
            ),
            sort_keys=True,
        ).encode()
    )
    for name in ("latitude", "longitude", *keys):
        digest.update(ds[name].values.astype("<f8").tobytes())
        ds[name].attrs = {}
    ds.vod.attrs["units"] = "1"
    dest = folder / (digest.hexdigest() + ".nc")
    if not dest.exists():
        atomic_nc(ds, dest, validate=screened)
    return dest


def select_vod(directory, issue, review, max_age):
    issue = utc(issue)
    if (
        review.get("formulation") != FORMULATION
        or not review.get("case_sha256")
        or not np.isfinite(max_age)
        or max_age <= 0
    ):
        raise ValueError("Unverified VOD profile or maximum age")
    best = None
    status = "missing"
    for path in sorted(Path(directory).glob("*.nc")):
        try:
            with xr.open_dataset(path) as ds:
                if any(ds.attrs.get(k) != review.get(k) for k in PROFILE):
                    raise ValueError("Unreviewed processing")
                start, end, available = (
                    utc(ds.attrs[k]) for k in ("start_utc", "end_utc", "available_utc")
                )
                ingested = utc(ds.attrs["ingested_utc"])
                if not start <= end <= available <= ingested:
                    raise ValueError("Invalid VOD dates")
                if ingested > issue:
                    continue
                age = (issue - end).total_seconds() / 3600
                if age > max_age:
                    status = "stale"
                    continue
                if best is None or (end, available) > best[:2]:
                    field = screened(ds).load()
                    if ds.processing_version == SMOS_PROFILE:
                        field = field.where(
                            ds.last_obs_unix.load()
                            >= issue.timestamp() - max_age * 3600
                        )
                        # Only structurally empty bins may receive a coastal estimate.
                        # Never replace a bin excluded by the freshness check.
                        field = field.assign_coords(empty_bin=ds.days_used.load() == 0)
                    if not field.notnull().any():
                        continue
                    best = (
                        end,
                        available,
                        field,
                        dict(
                            vod_source=SOURCE,
                            vod_start_utc=start.isoformat(),
                            vod_end_utc=end.isoformat(),
                            vod_available_utc=available.isoformat(),
                            vod_ingested_utc=ingested.isoformat(),
                            vod_age_hours=age,
                            vod_processing_version=str(ds.processing_version),
                            vod_observation_id=str(ds.observation_id),
                        ),
                    )
        except Exception:
            logging.warning(
                "Rejected a VOD candidate with incompatible data or provenance"
            )
            if status == "missing":
                status = "invalid"
    return (None, dict(vod_status=status)) if best is None else best[2:]


def align_vod(field, land):
    """Keep nearest values. Estimate only empty bins straddling the land mask.

    Restrict the bilinear stencil to original, timely donors on the same
    connected landmass, at most one source interval away. No iterative filling.
    """
    source = field.reset_coords(drop=True)
    target = dict(latitude=land.latitude, longitude=land.longitude)
    direct = source.interp(**target, method="nearest").where(land)
    estimated = xr.zeros_like(land, dtype=bool)
    if "empty_bin" not in field.coords or not (land & direct.isnull()).any():
        return direct, estimated

    source = field.sortby("latitude").sortby("longitude")
    y, x = source.latitude.values, source.longitude.values
    # Index of the bin containing each target centre, using the same tie
    # convention as scipy nearest interpolation (lower on an exact tie).
    rows, cols = [
        np.searchsorted((axis[1:] + axis[:-1]) / 2, points)
        for axis, points in ((y, land.latitude.values), (x, land.longitude.values))
    ]
    bins = np.ix_(rows, cols)
    sea = np.zeros(source.shape, dtype=bool)
    np.logical_or.at(sea, bins, ~land.values)
    eligible = (
        (sea & source.empty_bin.values)[bins] & land.values & direct.isnull().values
    )
    i, j = np.where(eligible)
    if not len(i):
        return direct, estimated
    lat, lon = land.latitude.values[i], land.longitude.values[j]
    components, _ = label(land.values)
    donor = (
        land.copy(data=components)
        .reindex(
            latitude=y, longitude=x, method="nearest", tolerance=0.025001, fill_value=0
        )
        .values
    )
    total = np.zeros(len(i))
    weights = np.zeros(len(i))
    for di, dj in ((0, 0), (0, 1), (1, 0), (1, 1)):
        r = np.clip(np.searchsorted(y, lat) - 1, 0, len(y) - 2) + di
        c = np.clip(np.searchsorted(x, lon) - 1, 0, len(x) - 2) + dj
        dy, dx = abs(y[r] - lat) / 0.5, abs(x[c] - lon) / 0.5
        values = source.values[r, c]
        w = (1 - dy) * (1 - dx)
        valid = (
            (donor[r, c] == components[i, j])
            & np.isfinite(values)
            & (dy**2 + dx**2 <= 1 + 1e-12)
            & (w > 1e-12)
            & (lat >= y[0])
            & (lat <= y[-1])
            & (lon >= x[0])
            & (lon <= x[-1])
        )
        total[valid] += w[valid] * values[valid]
        weights[valid] += w[valid]
    ok = weights > 0
    direct.values[i[ok], j[ok]] = total[ok] / weights[ok]
    estimated.values[i[ok], j[ok]] = True
    return direct, estimated


def attach(out, issue):
    out.attrs.update(
        vod_issue_utc=utc(issue).isoformat(),
        vod_coverage_pct=0.0,
        vod_status="unverified",
        fopi_quality="unavailable",
    )
    review = os.environ.get("AMP_VOD_REVIEW")
    if not review:
        return
    age = float(os.environ["AMP_VOD_MAX_AGE_HOURS"])
    vod, meta = select_vod(
        ROOT / "vod", issue, json.loads(Path(review).read_text()), age
    )
    out.attrs.update(meta, vod_max_age_hours=age)
    if vod is None:
        return
    land = out.fwi.notnull().any("time")
    aligned, estimated = align_vod(vod, land)
    coverage = float(aligned.count() / land.sum()) * 100
    if not coverage:
        out.attrs.update(vod_status="no_coverage")
        return
    out["vod"] = aligned
    out["vod_coastal_estimate"] = estimated.astype("int8")
    out.attrs.update(
        vod_alignment=COAST_METHOD if "empty_bin" in vod.coords else "nearest",
        vod_coastal_cells=int(estimated.sum()),
    )
    out["fopi"] = fopi_vod(out.fwi, aligned)
    out.attrs.update(
        vod_coverage_pct=coverage, vod_status="available", fopi_quality="vod_screened"
    )
