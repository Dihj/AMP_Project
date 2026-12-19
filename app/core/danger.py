"""Absolute display classes. Thresholds are inclusive at their lower bound."""

import numpy as np

LABELS = ["Faible", "Modéré", "Élevé", "Très élevé", "Extrême", "Extrême+"]
SCALES = {
    "fwi": dict(
        levels=[0, 11.2, 21.3, 38, 50, 70],
        labels=LABELS,
        colors=["#98FBB2", "#D2E351", "#E6A900", "#D66610", "#B4070C", "#320212"],
    ),
    "fopi": dict(
        levels=[0, 0.2, 0.4, 0.6, 0.8],
        labels=LABELS[:5],
        colors=["#4843d6", "#69c9ff", "#ffdc4f", "#f88a28", "#c30e30"],
        unavailable="#b6b6bb",
    ),
    "relatif": dict(
        levels=[0, 1, 2, 3],
        labels=["< P90", "P90 à < P95", "P95 à < P99", "≥ P99"],
        colors=["#d9d9d9", "#9ecae1", "#4292c6", "#54278f"],
    ),
}


def relative_classes(fwi, thresholds):
    if not np.allclose(thresholds.percentile.values, [0.90, 0.95, 0.99]):
        raise ValueError("Expected P90, P95 and P99")
    if int(thresholds.attrs["end_year"]) >= int(fwi.time.dt.year.min()):
        raise ValueError("Threshold reference overlaps forecast")
    selected = thresholds.threshold.sel(month=fwi.time.dt.month).drop_vars("month")
    selected = selected.interp(latitude=fwi.latitude, longitude=fwi.longitude, method="nearest")
    valid = selected.notnull().all("percentile") & (selected.diff("percentile") > 0).all("percentile")
    return (fwi >= selected).sum("percentile").where(valid & np.isfinite(fwi)).transpose(*fwi.dims)
