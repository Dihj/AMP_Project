# Fire weather methodology

## Weather and moisture codes

The [Canadian Forest Fire Weather Index System](https://cwfis.cfs.nrcan.gc.ca/downloads/docs/en/references/seasonal-forecast/seasonal-forecast-backgrounder.pdf) uses local standard noon. Madagascar noon falls at 09:00 UTC year-round.

The [AIFS archive](https://dynamical.org/catalog/ecmwf-aifs-single-forecast/) provides valid times from the forecast initialization and lead time. The calculation uses exact samples when available. Otherwise, it linearly interpolates temperature and dew point at 2 m and the two wind components at 10 m across intervals of at most six hours. Missing boundaries invalidate the estimate.

For temperature T and dew point D in °C, relative humidity is 100 × exp[17.67 × (D / (D + 243.5) − T / (T + 243.5))], bounded to 0–100%. Wind speed is √(u² + v²). The application supplies m/s with units to xclim 1.0.1, which converts speed to km/h.

Each precipitation flux in kg m⁻² s⁻¹ represents the preceding interval. Its contribution in mm equals the flux multiplied by the seconds of overlap with the preceding 24 hours ending at 09:00 UTC. A prior forecast cycle covers the period before initialization. Each interval contributes once. Partial intervals assume a constant rate. Convective rainfall timing remains uncertain.

The weather map uses local civil days beginning at 21:00 UTC on the preceding date. Daily temperature maxima, humidity minima, mean wind and precipitation totals can differ from the noon inputs. The 0.05° display grid interpolates coarser forecasts and retains their spatial limitations.

The recursive calculation starts from the preceding day's fine fuel moisture code (FFMC), duff moisture code (DMC) and drought code (DC). A new reconstruction starts at 85, 6 and 15 respectively. Consecutive daily updates reduce sensitivity to these initial values. Signed latitude controls the seasonal factors. The tropical band and the Southern Hemisphere tables represent different day-length regimes.

The xclim calculation returns DC, DMC, FFMC, initial spread index (ISI), buildup index (BUI) and FWI in that order. ISI combines wind and fine fuel moisture. BUI combines DMC and DC. FWI combines ISI and BUI. The system describes weather-related danger. Its performance across Madagascar's fuel types requires regional evaluation.

## Vegetation and occurrence risk

The FOPI calculation follows the LAI and burned-area fit in [Di Giuseppe (2023), Table 1](https://doi.org/10.1088/1748-9326/acd2ee). The [author's derivation](https://github.com/fdg10371/Jupyter_notebooks/blob/main/FOPI_derivation.ipynb) provides the negative exponents and natural logarithm. For positive FWI, f = ln(FWI) and v = LAI / 10.

    FOPI = exp(−((v − 0.7) / 0.7)⁴ − ((f − 12.6) / 9.8)⁴)

The limiting score at FWI zero is zero. Missing or invalid inputs remain missing. The fixed LAI normalization of 10 m²/m² reflects the product range. The original training maximum remains uncertain. The published fit estimates relative risk. Local probability calibration requires independent validation with spatial and temporal holdouts.

The leaf area inputs are screened [MODIS](https://developers.google.com/earth-engine/datasets/catalog/MODIS_061_MOD15A2H) or [CDS Sentinel-3](https://cds.climate.copernicus.eu/datasets/satellite-lai-fapar) observations. The newest eligible period must end within 32 days of initialization. CDS takes precedence on a tie. MODIS composites can combine the most recent valid samples at each location, with a minimum valid area fraction of 50% per forecast cell. The same LAI field applies across the forecast horizon.

[MODIS NDVI](https://developers.google.com/earth-engine/datasets/catalog/MODIS_061_MOD13Q1/) is a separate measure of vegetation greenness. Terra and Aqua each supply 16-day composites. Quality screening removes fill values, cloud, shadow, snow and water. Valid counts from −2000 to 10000 convert to physical values with a factor of 0.0001 applied once. Trends compare observations on common spatial support.

## Interpretation

Absolute FWI classes start at 0, 11.2, 21.3, 38, 50 and 70. FOPI display classes start at 0, 0.2, 0.4, 0.6 and 0.8. These boundaries lack local predictive validation.

Relative FWI uses monthly historical FWI percentiles P90, P95 and P99 at each reference cell. A region with a low historical baseline can exceed P95 at a lower FWI than a dry region. Unavailable or indistinguishable thresholds leave the relative class undefined.

District statistics use the spherical area of cells whose centres fall within the boundary. The alert rule requires adjacent cells and at least 10% of the area at or above the class. The lowest class also requires at least 90% coverage. These are operational criteria. Stale forecasts suppress alerts.

FIRMS detections and monthly fire climatology provide separate observational context. Satellite coverage, clouds and overpass times affect detection. The [DGM vigilance service](https://www.meteomadagascar.mg/vigilance/) remains the source of official warnings.
