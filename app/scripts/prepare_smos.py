"""Prepare a candidate VOD field from receipted SMOS v700 swaths for review."""

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from app.core.fopi import fopi_vod
from app.core.products import METHOD, PRODUCT, ROOT, atomic_nc, writer_lock
from app.core.vod import SOURCE, SMOS_PROFILE, screened, utc
from app.scripts.download_smos import cached
from app.scripts.smos_catalog import DAY, PRODUCT as BASENAME, TAU, catalogue

QA = "v700 R2/R3, clear confidence, positive DQX, surface exclusions, VOD 0..1"
WINDOW = "10 completed UTC dates, equal pass/node/day means, 0.5 degree bins"
EXCLUDE = {
    "FL_BARREN": 4,
    "FL_TOPO_S": 8,
    "FL_OW": 32,
    "FL_SNOW_MIX": 64,
    "FL_SNOW_WET": 128,
    "FL_SNOW_DRY": 256,
    "FL_FROST": 2048,
    "FL_ICE": 4096,
    "FL_WETLANDS": 8192,
    "FL_FLOOD_PROB": 16384,
}


def check_masks(field, expected):
    masks = dict(zip(field.flag_meanings.split(), field.flag_masks, strict=True))
    if any(masks.get(name) != value for name, value in expected.items()):
        raise ValueError("Unexpected SMOS flag definitions")


def observations(raw):
    """Local screening policy. Read bits before CF turns the zero bitset into NaN."""
    keys = [
        "Latitude",
        "Longitude",
        TAU,
        TAU + "_DQX",
        "Confidence_Flags",
        "Processing_Flags",
        "Science_Flags",
        "Grid_Point_ID",
        "Days",
        "Seconds",
    ]
    if any(
        raw[k].dims != ("n_grid_points",)
        or raw[k].attrs.get("scale_factor", 1) != 1
        or raw[k].attrs.get("add_offset", 0) != 0
        for k in keys
    ):
        raise ValueError("Unsupported SMOS geometry or packing")
    for k, unit in zip(keys[:4], ("deg", "deg", "Np", "Np")):
        if raw[k].attrs.get("units") != unit or raw[k].attrs.get("_FillValue") != -999:
            raise ValueError("Unexpected SMOS units or fill")
    check_masks(raw.Science_Flags, EXCLUDE)
    check_masks(raw.Processing_Flags, {"FL_R3": 2, "FL_R2": 4})
    if any(raw[k].attrs.get("_FillValue") != 0 for k in keys[4:7]):
        raise ValueError("Unexpected SMOS flag fill")
    y, x, tau, dqx, confidence, processing, science, node, day, second = (
        raw[k].values for k in keys
    )
    # Only masks represented unambiguously by this baseline are used.
    keep = (
        (y >= -26)
        & (y <= -10)
        & (x >= 43)
        & (x <= 51)
        & (tau >= 0)
        & (tau <= 1)
        & np.isfinite(dqx)
        & (dqx > 0)
        & (confidence == 0)
        & np.isin(processing, [2, 4, 6])
        & (science != 0)
        & ((science & sum(EXCLUDE.values())) == 0)
        & (node > 0)
    )
    if np.any(second[keep] >= 86400):
        raise ValueError("Invalid observation time")
    stamp = pd.to_datetime(
        day[keep], unit="D", origin="2000-01-01", utc=True
    ) + pd.to_timedelta(second[keep], unit="s")
    return pd.DataFrame(
        dict(
            node=node[keep],
            stamp=stamp,
            latitude=np.floor(y[keep].astype(float) * 2 + 0.5) / 2,
            longitude=np.floor(x[keep].astype(float) * 2 + 0.5) / 2,
            vod=tau[keep].astype(float),
        )
    )


def read_swath(path, now):
    name = BASENAME.fullmatch(path.name)
    if not name or name[3] != "700" or not cached(path):
        raise ValueError("Missing or unsupported SMOS product")
    receipt = json.loads(path.with_suffix(".json").read_text())
    received = utc(receipt["received_utc"])
    start, stop = (
        pd.Timestamp(datetime.strptime(token, "%Y%m%dT%H%M%S"), tz="UTC")
        for token in (name[1], name[2])
    )
    if not start <= stop <= received <= now or start.date() != stop.date():
        raise ValueError("Invalid SMOS acquisition or receipt time")
    with xr.open_dataset(path, decode_cf=False, engine="netcdf4") as raw:
        expected = {
            "FH:File_Name": path.stem,
            "FH:Mission": "SMOS",
            "FH:File_Type": "MIR_SMUDP2",
            "FH:Source:Creator_Version": "700",
        }
        if any(str(raw.attrs.get(k)) != v for k, v in expected.items()):
            raise ValueError("SMOS identity mismatch")
        table = observations(raw)
    if not table.stamp.between(start, stop).all():
        raise ValueError("Observation outside SMOS acquisition")
    return table, receipt["sha256"], received


def aggregate(table):
    if table.empty:
        raise ValueError("No screened VOD")
    if table.duplicated(["node", "stamp"]).any():
        raise ValueError("Duplicate SMOS retrieval")
    spatial = ["latitude", "longitude"]
    table = table.assign(
        day=table.stamp.dt.floor("D"), seconds=table.stamp.map(lambda t: t.timestamp())
    )
    means = dict(vod=("vod", "mean"), seconds=("seconds", "max"))
    daily_nodes = table.groupby(spatial + ["day", "node"]).agg(**means).reset_index()
    daily = daily_nodes.groupby(spatial + ["day"]).agg(**means).reset_index()
    cells = daily.groupby(spatial).agg(**means, days_used=("day", "size"))
    ds = (
        cells.rename(columns={"seconds": "last_obs_unix"})
        .to_xarray()
        .reindex(latitude=np.arange(-26, -9.9, 0.5), longitude=np.arange(43, 51.1, 0.5))
    )
    ds["days_used"] = ds.days_used.fillna(0).astype("int8")
    ds["qa_pass"] = ds.vod.notnull().astype("int8")
    ds.vod.attrs["units"] = "1"
    return ds


def prepare(folder, end, files, *, diagnostic=False):
    now = pd.Timestamp.now("UTC")
    paths = [folder / "raw" / Path(url).name for url in files]
    dates = [
        datetime.strptime(BASENAME.fullmatch(p.name)[1], "%Y%m%dT%H%M%S").date()
        for p in paths
    ]
    window = {end - i * DAY for i in range(10)}
    if not dates or not set(dates) <= window or end >= now.date():
        raise ValueError("Expected completed UTC dates in the requested window")
    if not diagnostic and set(dates) != window:
        raise ValueError("Incomplete ten-day catalogue")
    frames, hashes, receipts = zip(*(read_swath(p, now) for p in paths))
    table = pd.concat(frames, ignore_index=True)
    ds = aggregate(table)
    manifest = json.dumps(dict(zip((p.name for p in paths), hashes)), sort_keys=True)
    identity = hashlib.sha256(manifest.encode()).hexdigest()
    ds.attrs.update(
        source=SOURCE,
        observation_id=identity,
        granules=manifest,
        processing_version="diagnostic-only" if diagnostic else SMOS_PROFILE,
        qa_method=QA,
        window_method="partial diagnostic" if diagnostic else WINDOW,
        window_end_date=str(end),
        start_utc=table.stamp.min().isoformat(),
        end_utc=table.stamp.max().isoformat(),
        received_utc=max(receipts).isoformat(),
        available_utc=pd.Timestamp.now("UTC").isoformat(),
    )
    print(
        f"SMOS files={len(paths)} screened retrievals={len(table)} grid cells={int(ds.vod.count())}"
    )
    if diagnostic:
        with xr.open_dataset(PRODUCT) as forecast:
            if forecast.attrs.get("method") != METHOD:
                raise ValueError("Incompatible FWI")
            ds["fwi"] = forecast.fwi.interp(
                latitude=ds.latitude, longitude=ds.longitude, method="nearest"
            ).load()
            ds.attrs.update(fwi_issued_utc=forecast.issued_utc)
        ds["fopi_diagnostic"] = fopi_vod(ds.fwi, ds.vod)
        dest = folder / f"diagnostic-{end}.nc"
    else:
        dest = folder / "candidate.nc"
        if dest.exists():
            with xr.open_dataset(dest) as old:
                if old.attrs.get("window_end_date", "") > str(end):
                    raise ValueError("Refusing to regress SMOS window")
                if (
                    old.attrs.get("observation_id") == identity
                    and old.attrs.get("processing_version") == SMOS_PROFILE
                ):
                    screened(old)
                    return dest
    atomic_nc(ds, dest, validate=None if diagnostic else screened)
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=datetime.now(timezone.utc).date() - DAY,
    )
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Offline comparison only, permits partial windows",
    )
    args = parser.parse_args()
    folder = ROOT / "smos"
    with writer_lock(folder / "download"):
        if args.diagnostic:
            files = [
                p
                for p in (folder / "raw").glob("*.nc")
                if (match := BASENAME.fullmatch(p.name))
                and args.end - 9 * DAY
                <= datetime.strptime(match[1], "%Y%m%dT%H%M%S").date()
                <= args.end
            ]
        else:
            files = catalogue(args.end)
        print(prepare(folder, args.end, files, diagnostic=args.diagnostic))


if __name__ == "__main__":
    main()
