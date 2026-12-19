"""Offline blocked evaluation. Never changes the operational coefficients."""

import argparse
import json

import numpy as np
import pandas as pd
from sklearn.calibration import calibration_curve
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


def scores(y, score, cut):
    y = np.asarray(y, bool)
    pred = np.asarray(score) >= cut
    hit = int((pred & y).sum())
    false = int((pred & ~y).sum())
    missed = int((~pred & y).sum())

    def ratio(n, d):
        return n / d if d else None

    return dict(
        n=len(y),
        events=int(y.sum()),
        hits=hit,
        false_alarms=false,
        misses=missed,
        pod=ratio(hit, hit + missed),
        recall=ratio(hit, hit + missed),
        precision=ratio(hit, hit + false),
        far=ratio(false, hit + false),
        csi=ratio(hit, hit + missed + false),
        roc_auc=roc_auc_score(y, score) if y.any() and not y.all() else None,
        average_precision=average_precision_score(y, score) if y.any() else None,
    )


def evaluate(df, split, holdout):
    # Require known observation opportunities and as-issued, pre-event features.
    df = df.copy()
    for key in ("issued", "ndvi_available", "start", "end"):
        df[key] = pd.to_datetime(df[key], utc=True, errors="raise")
    if not ((df.ndvi_available <= df.issued) & (df.issued <= df.start) & (df.start < df.end)).all():
        raise ValueError("Future information, missing dates or invalid outcome window")
    if df.duplicated(["cell", "start"]).any() or (df.groupby("cell").block.nunique() != 1).any():
        raise ValueError("Repeated cases or inconsistent spatial blocks")
    if df[["block", "cell"]].isna().any().any():
        raise ValueError("Missing spatial group")
    cases = df.sort_values(["cell", "start"])
    if (cases.groupby("cell").end.shift() > cases.start).any():
        raise ValueError("Overlapping event windows")
    df = df[
        (df.observable == 1)
        & df.fire.isin([0, 1])
        & df.ndvi.between(-0.2, 1)
        & (df.fwi >= 0)
        & np.isfinite(df.fwi)
    ]
    split = pd.to_datetime(split, utc=True)
    train = df[(df.end <= split) & ~df.block.isin(holdout)]
    test = df[(df.issued >= split) & df.block.isin(holdout)]
    if train.fire.nunique() != 2 or test.fire.nunique() != 2:
        raise ValueError("Both classes required on each side")

    # Learn month effects within the model. Never encode a row with its own outcome.
    def features(part):
        month = np.eye(12)[part.start.dt.month.to_numpy() - 1]
        return np.column_stack([part.fwi, part.ndvi, month])

    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000))
    model.fit(features(train), train.fire)
    probability = model.predict_proba(features(test))[:, 1]
    observed, predicted = calibration_curve(test.fire, probability, n_bins=10, strategy="quantile")
    return dict(
        train=len(train),
        test=len(test),
        fwi=scores(test.fire, test.fwi, 21.3),
        candidate=scores(test.fire, probability, 0.5),
        brier=brier_score_loss(test.fire, probability),
        predicted=predicted.tolist(),
        observed=observed.tolist(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv")
    parser.add_argument("split")
    parser.add_argument("holdout", nargs="+")
    args = parser.parse_args()
    print(
        json.dumps(
            evaluate(pd.read_csv(args.csv, dtype={"block": str}), args.split, args.holdout), indent=2
        )
    )
