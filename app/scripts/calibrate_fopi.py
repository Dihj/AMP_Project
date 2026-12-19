"""Fit and evaluate logistic recalibration of the legacy LAI or NDVI score, separately by lead."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import expit, logit
from sklearn.calibration import calibration_curve
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss

from app.core.fopi import LAI_FORMULATION as FORMULATION
from app.scripts.validate_occurrence import scores


def calibrate(frame, split, holdout):
    df = frame.copy()
    if "lai_available" in df:
        if df.lai_source.isna().any() or df.lai_source.nunique() != 1:
            raise ValueError("Calibrate each LAI product separately")
        if not df.fopi_method.eq(FORMULATION).all():
            raise ValueError("Incompatible LAI model")
        dates = ["lai_available"]
    else:
        dates = ["ndvi_available", "climatology_end"]
    for name in ("issued", *dates, "start", "end"):
        df[name] = pd.to_datetime(df[name], utc=True, errors="raise")
    split = pd.to_datetime(split, utc=True)
    if df[["cell", "block", "lead"]].isna().any().any() or not df.lead.isin(range(4)).all():
        raise ValueError("Missing spatial keys or invalid forecast lead")
    if not (
        (
            df.lai_available <= df.issued
            if "lai_available" in df
            else ((df.ndvi_available <= df.issued) & (df.climatology_end < df.issued))
        )
        & (df.issued <= df.start)
        & (df.end - df.start == pd.Timedelta(days=1))
    ).all():
        raise ValueError("Invalid observation window or future information")
    if (df.groupby("cell").block.nunique() != 1).any():
        raise ValueError("Inconsistent spatial blocks")
    df = df.sort_values(["cell", "lead", "start"])
    if (df.groupby(["cell", "lead"]).end.shift() > df.start).any():
        raise ValueError("Duplicate or overlapping outcomes")
    valid = (df.observable == 1) & df.fire.isin([0, 1]) & df.fopi.between(0, 1, inclusive="neither")
    valid &= np.isfinite(df.fwi) & (df.fwi >= 0)
    report = dict(
        target="MODIS detection within 24 h given observable coverage",
        excluded=int((~valid).sum()),
        leads={},
    )
    if "lai_available" in df:
        report.update(fopi_method=FORMULATION, lai_source=str(df.lai_source.iloc[0]))
    for lead, part in df[valid].groupby("lead"):
        held = part.block.isin(holdout)
        train = part[(part.end <= split) & ~held]
        test = part[(part.issued >= split) & held]
        if train.fire.nunique() != 2 or test.fire.nunique() != 2 or train.fopi.nunique() < 2:
            raise ValueError(f"Insufficient independent cases for lead {lead}")
        regularization = {"alpha": 0.0} if "alpha" in LogisticRegression().get_params() else {"C": np.inf}
        model = LogisticRegression(**regularization, max_iter=1000, tol=1e-9)
        model.fit(logit(train[["fopi"]].to_numpy()), train.fire)
        a, b = float(model.intercept_[0]), float(model.coef_[0, 0])
        p = expit(a + b * logit(test.fopi.to_numpy()))
        obs, pred = calibration_curve(test.fire, p, n_bins=10, strategy="quantile")
        report["leads"][str(int(lead))] = dict(
            intercept=a,
            slope=b,
            train=len(train),
            test=len(test),
            train_events=int(train.fire.sum()),
            fwi=scores(test.fire, test.fwi, 21.3),
            original=scores(test.fire, test.fopi, 0.4),
            brier_original=float(brier_score_loss(test.fire, test.fopi)),
            brier_calibrated=float(brier_score_loss(test.fire, p)),
            brier_baseline=float(brier_score_loss(test.fire, np.full(len(test), train.fire.mean()))),
            predicted=pred.tolist(),
            observed=obs.tolist(),
        )
    if not report["leads"]:
        raise ValueError("No observable cases with valid scores")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv")
    parser.add_argument("split")
    parser.add_argument("holdout", nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = pd.read_csv(args.csv, dtype={"block": str, "cell": str})
    result = calibrate(data, args.split, args.holdout)
    result.update(split=args.split, held_out=args.holdout)
    with args.output.open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
