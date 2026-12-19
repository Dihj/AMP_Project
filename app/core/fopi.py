"""Di Giuseppe (2023), Eq. 1, Table 1. LAI fit against burned area."""

import numpy as np
import xarray as xr

FORMULATION = "DiGiuseppe2023-LAI-BA-table1"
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
    score = score.where(fwi != 0, 0).where(valid).transpose(*fwi.dims).rename("fopi")
    score.attrs = dict(
        units="1",
        long_name="Fire Occurrence Probability Index (LAI, burned area)",
        doi=DOI,
        formulation=FORMULATION,
        lai_reference_max=float(reference_max),
        formula="exp(-((ln(FWI)-12.6)/9.8)^4-((LAI/lai_reference_max-0.7)/0.7)^4)",
    )
    return score
