"""Isolate corrected products from legacy data. Publish one complete snapshot."""

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import xarray as xr

DATA = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[2] / "data")).resolve()
ROOT = Path(os.getenv("AMP_PRODUCT_DIR", DATA / "operational_v3")).resolve()
PRODUCT = ROOT / "forecast.nc"
STATE = ROOT / "state.nc"
METHOD = "cffdrs-r-4d20a303-lat-09Z-v3"


def atomic_nc(ds, path, *, compress=False, validate=None, retain=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        encoding = {k: {"zlib": True, "complevel": 2} for k in ds.data_vars} if compress else {}
        ds.drop_encoding().to_netcdf(tmp, encoding=encoding)
        with xr.open_dataset(tmp) as check:
            if check.sizes != ds.sizes:
                raise ValueError("Incomplete NetCDF")
            if validate:
                validate(check)
        tmp.chmod(0o644)
        if retain is not None:
            retain.parent.mkdir(parents=True, exist_ok=True)
            os.link(tmp, retain)
        try:
            os.replace(tmp, path)
        except BaseException:
            if retain is not None:
                retain.unlink(missing_ok=True)
            raise
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def writer_lock(path=STATE):
    import fcntl

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def stale(ds):
    today = pd.Timestamp.now("Indian/Antananarivo").date()
    return pd.Timestamp(ds.time.values[0]).date() < today
