"""Gate a preprocessed VOD profile on a collocated archived notebook comparison."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import xarray as xr

from app.core.fopi import FORMULATION, NOTEBOOK, fopi_vod
from app.core.vod import PROFILE, screened, utc


def verify(path):
    with xr.open_dataset(path) as ds:
        if ds.attrs.get("reference_notebook") != NOTEBOOK:
            raise ValueError(
                "Reference must be generated independently with the pinned notebook"
            )
        if (
            not utc(ds.start_utc)
            <= utc(ds.end_utc)
            <= utc(ds.available_utc)
            <= utc(ds.ingested_utc)
            <= utc(ds.issue_utc)
        ):
            raise ValueError("Invalid archive chronology")
        value = fopi_vod(ds.fwi, screened(ds))
        if value.dims != ds.notebook_score.dims:
            raise ValueError("Mismatched reference")
        valid = np.isfinite(value.values) & (ds.fwi.values > 0)
        if not valid.any() or not np.array_equal(
            valid, np.isfinite(ds.notebook_score.values)
        ):
            raise ValueError(
                "Reference must cover exactly the screened positive-FWI pairs"
            )
        delta = np.abs(value.values[valid] - ds.notebook_score.values[valid])
        if delta.max() > 1e-12:
            raise ValueError("Notebook score mismatch")
        return dict(
            {k: ds.attrs[k] for k in PROFILE},
            formulation=FORMULATION,
            case_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            pairs=int(valid.sum()),
            max_error=float(delta.max()),
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    report = verify(args.case)
    with args.output.open("x") as file:
        json.dump(report, file, indent=2)
