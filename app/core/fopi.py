"""Di Giuseppe (2023), Eq. 1, Table 1. VOD and legacy LAI burned-area fits."""

import numpy as np
import xarray as xr

LAI_FORMULATION = "DiGiuseppe2023-LAI-BA-table1"
DOI = "10.1088/1748-9326/acd2ee"


def fopi_lai(fwi, lai, reference_max):
    """The author's executable notebook resolves the signs of the two quartics."""
    if not np.isfinite(reference_max) or reference_max <= 0:
        raise ValueError("Invalid LAI normalization")
    if set(lai.dims) != {"latitude", "longitude"}:
        raise ValueError("Expected one physical LAI map")
    xr.align(fwi, lai, join="exact")
    valid = np.isfinite(fwi) & (fwi >= 0) & (lai >= 0) & (lai <= reference_max)
    # Zero FWI has a zero limiting score. Keep missing and invalid cells missing.
    log_fwi = np.log(fwi.where(fwi > 0, 1).astype("float64"))
    v = lai.astype("float64") / reference_max
    score = np.exp(-(((log_fwi - 12.6) / 9.8) ** 4) - ((v - 0.7) / 0.7) ** 4)
    score = (
        score.where(fwi != 0, 0)
        .where(valid)
        .transpose(*fwi.dims)
        .rename("fopi_lai_legacy")
    )
    score.attrs = dict(
        units="1",
        long_name="Fire Occurrence Probability Index (LAI, burned area)",
        doi=DOI,
        formulation=LAI_FORMULATION,
        lai_reference_max=float(reference_max),
        formula="exp(-((ln(FWI)-12.6)/9.8)^4-((LAI/lai_reference_max-0.7)/0.7)^4)",
    )
    return score


NOTEBOOK = "b430e1f19d1d5ad2433981dd56bd0e0139943e01"
FORMULATION = "DiGiuseppe2023-VOD-BA-" + NOTEBOOK[:12]
# F, a, b, x0, y0 in the recommended evaluation cell of FOPI_derivation.
PARAMETERS = (1.0, 0.56716912, 3.11504565, 0.64580504, 5.47653683)


def fopi_vod(fwi, vod):
    """Evaluate the VOD/BA fit on coincident cells, with no spatial interpolation."""
    spatial = {"latitude", "longitude"}
    if set(fwi.dims) not in (spatial, spatial | {"time"}) or set(vod.dims) not in (
        spatial,
        set(fwi.dims),
    ):
        raise ValueError("Expected matching spatial coordinates and optional time")
    for data in (fwi, vod):
        for axis in data.dims:
            if (
                axis not in data.indexes
                or not data.indexes[axis].is_unique
                or data.indexes[axis].hasnans
            ):
                raise ValueError("Missing or duplicate input coordinates")
    xr.align(fwi, vod, join="exact")
    # Values outside the fitted vegetation axis are unsupported, not truncated.
    valid = np.isfinite(fwi) & (fwi >= 0) & (vod >= 0) & (vod <= 1)
    scale, a, b, x0, y0 = PARAMETERS
    x = vod.astype(float)
    y = np.log(fwi.where(fwi > 0, 1).astype(float))
    value = scale * np.exp(-(((x - x0) / a) ** 4) - ((y - y0) / b) ** 4)
    value = value.where(fwi != 0, 0).where(valid).transpose(*fwi.dims).rename("fopi")
    value.attrs = dict(
        units="1",
        long_name="FOPI VOD burned-area fit, relative score",
        doi=DOI,
        formulation=FORMULATION,
        notebook_revision=NOTEBOOK,
        parameters_F_a_b_x0_y0=PARAMETERS,
    )
    return value
