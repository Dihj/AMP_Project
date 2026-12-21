# Fire weather methodology

The forecast combines classic daily Canadian FWI with separate measures of local unusualness and fuel availability. The production calculation is vectorized Python with a pinned, external R reference. No R runtime is required to publish. Code, state, the ERA5 reconstruction and the forecast share method `cffdrs-r-4d20a303-lat-09Z-v3`. The default product root is `DATA_DIR/operational_v3`. An explicit `AMP_PRODUCT_DIR` selects a separate root for all versioned products.

## AIFS weather at local standard noon

[Canadian fire weather guidance](https://cwfis.cfs.nrcan.gc.ca/downloads/docs/en/references/seasonal-forecast/seasonal-forecast-backgrounder.pdf) requires noon weather. Madagascar noon is 09:00 UTC year-round. The [Dynamical AIFS archive](https://dynamical.org/catalog/ecmwf-aifs-single-forecast/) uses UTC initialization plus lead time. In the regional Zarr sample (238 cycles) the native grid was 0.25° and steps were six hours.

* `temperature_2m` and `dew_point_temperature_2m` are instantaneous °C. `wind_u_10m` and `wind_v_10m` are instantaneous m/s. At 09 UTC take an exact sample or linearly interpolate these four fields between adjacent samples at most six hours apart. Reject missing brackets. With T and D in °C, RH in percent is 100 × exp[17.67 × (D / (D + 243.5) − T / (T + 243.5))], bounded to 0–100. Speed is √(u² + v²). Only the daily reference interface multiplies m/s by 3.6.
* `precipitation_surface` is a precipitation flux with `step_type=avg` in kg m⁻² s⁻¹ averaged over the preceding step. The interval ending at lead i begins at lead i−1. Ignore lead zero. Sum the rate times seconds overlapping the previous 09 UTC through today's 09 UTC. One kg m⁻² equals one mm. Use the prior cycle up to initialization and the current one thereafter. Coverage must be continuous. Negative or missing rates invalidate the cell. The uniform rate assumption splits a 06–12 UTC interval in half at 09 UTC. Convective rain within that interval cannot be timed exactly.
* The separate weather maps summarize native samples from 21 UTC the previous day to 21 UTC (local civil day), showing maximum temperature, minimum RH, mean wind and integrated rain. The 0.05° interpolated display and district grid adds no meteorological resolution. No despiking or smoothing is applied.

### Missing historical AIFS cycles

An initialization timestamp in the archive does not guarantee populated fields. For a historical noon and the prior cycle needed by a forecast, try the latest same-day initialization at or before 09 UTC first (normally 06 UTC, then 00 UTC). Require a complete regional native run through +30 hours. This covers the following day's 06 UTC handover even with a midnight initialization. Check instantaneous fields from lead zero, precipitation from the first positive lead, and spacing of at most six hours. Reject nonfinite values and negative rain rates before regridding. Apply the same checks to online and offline runs. Record the selected pair as `current_init_utc` and `prior_init_utc` and log rejected cycles. An earlier run has a longer forecast lead and may have a different bias.

Only an incomplete historical cycle permits this fallback. A read error, incompatible units or no complete candidate stops processing. The current forecast retains its requested cycle. Resume from the last complete state with `python -m app.scripts.update_fire_state` using the original product directory, source and archive settings. Omit `--start` on resume.

In a regional archive replay, the 21 January 2025 06 UTC cycle lacked the instantaneous fields at +0 and +12 hours and rain rates at +12 and +18 hours. The complete 00 UTC cycle supplied noon weather. For 21 January the rain window used 15 hours from 20 January 06 UTC and 9 hours from 21 January 00 UTC. For 22 January it used 21 hours from 21 January 00 UTC and 3 hours from 22 January 06 UTC. Independent interval sums matched across all 20,398 land cells (unweighted means 8.57 and 11.84 mm). A temporary two-day run with a standard test seed gave identical FFMC, DMC and DC after restarting between days. This checks continuity and does not estimate the server's historical state.

## Classic daily Canadian indices

The numerical reference is [cffdrs 1.10.0 at 4d20a303](https://github.com/cffdrs/cffdrs_r/blob/4d20a303bf94febccce62f068cc8ffad0fec57c1/R/fwi.r), with `lat.adjust=TRUE` and `batch=TRUE`, using the [Canadian daily equations](https://publications.gc.ca/site/eng/9.805607/publication.html). This version excludes hourly FWI2025. `app/core/classic.py` implements the full recurrence, including the reversible fine fuel conversion 250 × 59.5 / 101, RH ceiling 99.9999 at saturation, wetting above 0.5, 1.5 and 2.8 mm for FFMC, DMC and DC respectively, and the reference drying, spread and intensity functions. ISI uses updated FFMC and wind. BUI uses updated DMC and DC. FWI combines ISI and BUI.

Signed latitude φ in degrees selects each row of the January–December lookup tables below. The southern bands already contain the seasonal adjustment.

| Code | Latitude | Factors |
|---|---|---|
| DMC | φ ≤ −30 | 11.5 10.5 9.2 7.9 6.8 6.2 6.5 7.4 8.7 10 11.2 11.8 |
| DMC | −30 < φ ≤ −10 | 10.1 9.6 9.1 8.5 8.1 7.8 7.9 8.3 8.9 9.4 9.9 10.2 |
| DMC | −10 < φ ≤ 10 | 9 all months |
| DMC | 10 < φ ≤ 30 | 7.9 8.4 8.9 9.5 9.9 10.2 10.1 9.7 9.1 8.6 8.1 7.8 |
| DMC | φ > 30 | 6.5 7.5 9 12.8 13.9 13.9 12.4 10.9 9.4 8 7 6 |
| DC | φ ≤ −20 | 6.4 5 2.4 0.4 −1.6 −1.6 −1.6 −1.6 −1.6 0.9 3.8 5.8 |
| DC | −20 < φ ≤ 20 | 1.4 all months |
| DC | φ > 20 | −1.6 −1.6 −1.6 0.9 3.8 5.8 6.4 5 2.4 0.4 −1.6 −1.6 |

The tests include the exact boundaries and their neighbours at 10°S and 20°S. At 15°S both factors are continuous. Moisture codes follow each cell through consecutive dates. Only a new spin-up starts from FFMC 85, DMC 6 and DC 15. Missing weather or starting codes invalidate that cell and subsequent days. Updates stop before saving an incomplete land day. A retry resumes after the last saved day. Each forecast starts from yesterday's short-lead AIFS analysis proxy. Forecast days never advance persistent state. A model reconstruction cannot establish actual fuel moisture or remove all initial-condition sensitivity.

## Reproduction and archived replay

[Reference instructions and fixture licensing](../tests/reference/README.md) describe the independent R and notebook comparisons. With the archived regional cycles available locally, the first 06 UTC run was 1 May 2026. This covers the first complete rainfall window ending 2 May. Daily 06 UTC runs continued through 18 December. Using this entire continuous interval gives 231 days of spin-up before the forecast. Recheck availability for every archive. The starting date is specific to this sample.

```bash
export AMP_PRODUCT_DIR="$(mktemp -d)"
history="$PWD/data/operational_v2/aifs"
python -m app.scripts.update_fire_state --archive "$history" --start 2026-05-02 --date 2026-12-18
python -m app.scripts.update_operational_data --archive "$history" --init 2026-12-18T18 --local-lai --local-ndvi
```

The local replay used identical native arrays grouped by lead count for I/O efficiency. The 18 December 18 UTC cycle produced 19–22 December. Replay conservatively uses cycle time for the vegetation cutoff. It does not establish the actual historical issue time. The previous-day codes and identical forecast weather were passed to R as batched stations. This comparison checks the solver separately from meteorological accuracy.

| Maximum absolute error | FFMC | DMC | DC | ISI | BUI | FWI |
|---|---:|---:|---:|---:|---:|---:|
| Canadian and synthetic tests, 1,896 cell-days | 0 | 3.91e−14 | 0 | 7.11e−15 | 3.91e−14 | 4.26e−14 |
| AIFS replay, 20,398 cells × 4 days | 2.84e−14 | 7.82e−14 | 1.14e−13 | 3.29e−14 | 1.42e−13 | 5.15e−14 |

The maximum error against the separately rounded Canadian fixture was 0.00499617. The replay had no compatible ERA5 reference or verified VOD. Neither optional layer supplied values.

## VOD and burned-area FOPI

[Di Giuseppe (2023), Table 1](https://doi.org/10.1088/1748-9326/acd2ee) gives rounded coefficients. The [author's pinned notebook](https://github.com/fdg10371/Jupyter_notebooks/blob/b430e1f19d1d5ad2433981dd56bd0e0139943e01/FOPI_derivation.ipynb) labels the VOD and burned-area parameters in cell 16 (zero-based) and executes the recommended fit in cell 23. Use those displayed digits in order `F, a, b, x0, y0`. Other fit output and ROC examples in the notebook contain different values. No higher optimizer precision is assumed.

    x = VOD
    y = ln(FWI)
    (F, a, b, x0, y0) = (1, 0.56716912, 3.11504565, 0.64580504, 5.47653683)
    FOPI = F × exp(−((x − x0) / a)⁴ − ((y − y0) / b)⁴)

The rounded form has x0 and a equal to 0.6, y0 equal to 5.5 and b equal to 3.1. The application reproduced all 99 positive-FWI notebook evaluation pairs with zero measured difference in the test environment. Notebook training cell 8 sets whole rows with zero FWI to 0.001. For inference the app uses the zero limit at valid VOD, preserves missing data and rejects mismatched coordinates. The operational support restriction 0 ≤ VOD ≤ 1 is conservative and is not a universal SMOS validity range. Negative or nonfinite FWI is invalid. Burned area supplied the study target. The two predictors are FWI and VOD. There is no additional adjustment for hotspots, historical fires, LAI or NDVI. The output is a relative flammability score. Madagascar probability calibration would require independent burned-area verification across withheld years and regions.

### Satellite evidence and release criteria

The paper describes daily collection of ESA SMOS 2LSM retrievals at about 25 km, a ten-day moving mean and bilinear alignment to a regular 0.5° grid. The notebook opens `2020_VOD_runmean5_50km_timeint.nc` and selects `SM_IDW` alongside `FWI_2020_50km.nc`. A filename cannot establish window length, centering, weighting or variable semantics. The paired original inputs were unavailable in the checked [fire cube listing](https://zenodo.org/records/6779756) and [workflow release](https://zenodo.org/records/6572507).

The [SMOS catalogue](https://documentation.dataspace.copernicus.eu/Data/ComplementaryData/SMOS.html) lists MIR_SMUDP2. Check the specific processor version, native equal-area grid, nadir optical thickness, retrieval flags and uncertainty against the [ESA format documentation](https://step.esa.int/downloads/7.0/SMOS-BOX-FormatConversionUserGuide-5.6.0.pdf). Soil moisture is a different field. The [ESA access service](https://smos-diss.eo.esa.int/smos/faq.html) describes authenticated download. Authenticated HTTPS delivery worked locally for the operational baseline 700 NetCDF product. The original study's QA, orbit merging, window endpoints and exact target cell centres remain unresolved. The paper's nominal latency cannot certify issue-time availability.

#### Automated ESA acquisition

The [ESA SMOS service](https://smos-diss.eo.esa.int/smos/faq.html) provides authenticated explicit FTPS and public HTTPS catalogue searches. The default download route uses the ESA EO Sign In HTTPS form on port 443. The authenticated session stays in memory and the downloader refuses unexpected login destinations. Use a private terminal with the project environment active. The first command checks catalogue and sign-in connectivity without requesting credentials. The second prompts separately for username and password. Both fields are hidden and never saved. Empty fields prompt again locally.

```bash
python -m app.scripts.download_smos --check
python -m app.scripts.download_smos --prompt --latest
```

Omit `--latest` to request all candidate swaths in the ten completed UTC dates. Optionally select an inclusive final acquisition date with `--end YYYY-MM-DD`. Explicit passive FTPS is optional via `--transport ftps` and needs outbound TCP 21 plus passive data connections. Both routes verify TLS certificates. The downloader checks the catalogue links and records the receipt time, hash and field audit under `AMP_PRODUCT_DIR/smos/raw`. An identical cached file is skipped. Receipt time is local evidence of possession, not the provider's first publication time. The previous period is searched again on each run for late swaths. The files need a processor-specific scientific review before producing any VOD composite.

In the noninteractive publisher, `AMP_SMOS_DOWNLOAD=1` enables the same download with an externally provisioned runtime credential. It runs only on live refreshes. Connection failures and timeouts leave weather publication independent. The downloader does not substitute soil moisture for VOD or assign a QA rule based on the filename. Raw data is never consumed as a verified composite.

#### Madagascar VOD preparation

```bash
python -m app.scripts.download_smos --prompt --prepare --end 2026-12-18
python -m app.scripts.prepare_smos --end 2026-12-18 --diagnostic
```

The first command fetches missing catalogue matches and builds `AMP_PRODUCT_DIR/smos/candidate.nc` under one lock. Omit the date to end yesterday UTC. The second runs offline with a local v3 forecast and writes `smos/diagnostic-YYYY-MM-DD.nc`. It permits incomplete raw coverage for equation checks, can pair observations received after the original forecast, and is explicitly excluded from publication. A zero finite count on an individual overpass is allowed. Each selected swath must be present and match its SHA-256 receipt. Candidate generation requires returned swaths on all ten acquisition dates. A catalogue snapshot cannot exclude future late delivery.

The Madagascar adapter uses MIR_SMUDP2 baseline 700. Nadir optical thickness and its DQX are stored as unpacked values in nepers with fill −999. Use the optical thickness directly as dimensionless VOD. Require the reported product, acquisition interval and native node geometry. Compare Days since 2000-01-01 and Seconds with the acquisition interval, at whole-second precision. Skip no dates silently. Reject duplicates of the same node and second. Raw measurements outside 0–1 are excluded before averaging under the local fit support rule.

The local screening policy requires positive finite optical-thickness DQX and processing bits R2 and/or R3 only. Reject any set confidence bit. Baseline 700 declares zero as fill even on bit fields. Interpret raw confidence zero as no set warning only alongside a valid retrieval, nonzero science bits and valid DQX. Exclude flagged barren land, steep topography, open water, snow, frost, ice, wetlands and flooding. The NetCDF science masks overflow their declared 16-bit metadata type above bit 14. No higher bits are inferred. No additional RFI probability cutoff is assumed. These choices require review against processor documentation and local validation before use for decisions.

The operational adaptation uses the nearest half-degree bin centred on multiples of 0.5° within 43–51°E and 26–10°S. Average passes at each native node per UTC day, average contributing nodes in a bin, then average available daily means equally over the trailing ten completed dates. Empty cells stay missing. This spatial binning differs from the paper's bilinear interpolation. The candidate stores the input hashes, last receipt, processing time, contributing day count, and latest observation per cell. The approved age limit applies both to the newest retrieval in the field and to the last contributing observation in each cell. Where one day contributes, evidence remains sparse. Evaluate coverage and sensitivity to this sampling before approving a profile.

With `AMP_SMOS_DOWNLOAD=1`, set `AMP_SMOS_PREPARE=1` to include preparation in the same bounded job. Keep the VOD input unset until review. The candidate alone cannot activate the map. A new release of the screening, gridding or weighting code must change the processing version. A rejected update leaves prior eligible observations subject to their original age limits.

#### Madagascar staging case, 19 December 2026

The ten UTC dates 9–18 December returned 19 baseline 700 NetCDF files. Three passes had no finite optical thickness in the search box. The full set contained 30,499 finite regional retrievals before screening and 20,520 after screening. There were 204 supported 0.5° bins, each with six to nine contributing dates. The final raw file arrived at 19:20:33 UTC on 19 December. It was ineligible for the earlier 18:24 UTC forecast. A separate staging issue at 19:22 UTC used the same 06 UTC AIFS cycle and state through 18 December. All FWI values were identical to the earlier issue.

The independent evaluation used the parameter assignment and `_dfi` function from cell 23 of the pinned notebook, with VOD and natural-log FWI arrays at matching coordinates. For the half-degree comparison, sample FWI at matching cell centres. For the app comparison use the nearest supported bin at the display location, leaving missing bins missing. The maximum absolute difference was zero at machine precision for 800 positive half-degree pairs and 77,796 positive display pairs. These repeated spatial and temporal samples test implementation, not predictive skill.

| Forecast date | Mean FWI | Maximum FWI | Mean FOPI | Maximum FOPI |
|---|---:|---:|---:|---:|
| 19 Dec | 0.708 | 19.74 | 0.00954 | 0.5245 |
| 20 Dec | 1.288 | 20.82 | 0.02092 | 0.5573 |
| 21 Dec | 1.918 | 21.01 | 0.03635 | 0.5956 |
| 22 Dec | 2.399 | 23.72 | 0.05141 | 0.6430 |

The staging age cap of 240 hours was a sensitivity test only. All latest contributing times were between 03:23 and 14:27 UTC on 18 December. Caps of 48, 72, 96, 120 and 240 hours yielded identical coverage at the check time. A 24-hour cap excluded the entire field. Select a production limit using longer delivery records and regional validation. This single newly retrieved archive cannot establish routine latency.

Per day, 19,449 of 20,398 land cells had scores (95.35%). The 949 unsupported cells remain missing. Of these, 941 had a missing FWI neighbour in an 11 × 11 display-cell window or lay too close to the edge for that check. In latitude bands 26–22°S, 22–18°S, 18–14°S and 14–10°S, respective coverage counts were 4,897/5,151, 7,360/7,540, 6,388/6,796 and 804/911. A 0.05° rendering adds no independent meteorological or vegetation detail. The score is not a locally calibrated fire probability. Neither the independent equation comparison nor the staged Flask checks verify the original 2020 satellite preprocessing or approve this local screening policy.

#### Coastal alignment and map boundary

The preceding comparison records the original nearest-bin mapping. The same case was reissued locally at 19:37 UTC with alignment `nearest-with-coastal-bilinear-v1`. The input composite, age test, coefficients, FWI and supported nearest values are unchanged. This step adapts already processed satellite data to the Madagascar map. It does not reproduce the paper's unknown swath preprocessing.

* Only a target with land FWI and an empty nearest bin containing both land and sea centres is eligible. Require zero contributing days in that bin before the issue-time age check. A bin that failed freshness, a wholly inland gap or a generic upstream product receives no such estimate.
* Use the four surrounding original 0.5° centres. Accept a donor with finite, screened, timely VOD on the same four-connected land component and within one source interval in latitude/longitude space. For coordinate differences divided by 0.5°, assign weight `(1 - abs(dx)) * (1 - abs(dy))`. Normalize positive weights over accepted donors. One supported donor gives its value. Never use previously estimated cells. Never extend beyond the grid or give an unsupported island a mainland estimate.
* Calculate FOPI with the target FWI and estimated VOD. Store `vod_coastal_estimate` on the product, count these cells in point and district responses and identify the adaptation on the French map. A coarse value can still represent heterogeneous land or vegetation around bays. The distance cap and interpolation rule are local engineering choices. They need independent validation before regional alert use.
* The national overlay intersects the displayed pixels with the district polygons in Web Mercator. A cell whose centre is offshore stays transparent. Coastline clipping cannot resolve subgrid features or create observations. Both FWI and FOPI use the same underlying 0.05° centre mask.

| Latitude band | FWI cells | Nearest VOD | With coastal estimates |
|---|---:|---:|---:|
| 26–22°S | 5,151 | 4,897 | 5,151 |
| 22–18°S | 7,540 | 7,360 | 7,535 |
| 18–14°S | 6,796 | 6,388 | 6,750 |
| 14–10°S | 911 | 804 | 893 |
| Total | 20,398 | 19,449 | 20,329 |

The extra 880 estimates cover 99.66% of land centres together with the original scores. The remaining 69 are unavailable. The notebook equation agreed on all 81,316 positive display pairs, including estimates, at machine precision. Previously supported scores remained identical. Better coverage alone does not establish better predictive skill.

The FWI relatif control appears on page load when the published product carries the matching FWI method and a valid relative class on every forecast date. A missing reference leaves the endpoint unavailable. The monthly ERA5 reference remains optional. Reload the page after the first successful reference publication.

#### Browser alternative and raw-file inspection

Use the public [SMOS catalogue](https://smos-diss.eo.esa.int/oads/access/) to locate both orbit directions of MIR_SMUDP2 in NetCDF format. The following example selects 9–18 December 2026 by acquisition start in UTC for the Madagascar bounding box. The ten completed dates support a causal processing trial. Their inclusion in a catalogue does not establish the study's window alignment or actual availability at an earlier forecast issue.

```bash
python -m app.scripts.smos_catalog --end 2026-12-18
```

Open the generated HTML list under `DATA_DIR/smos/` in a browser signed in to ESA. Save the original files under `DATA_DIR/smos/raw/`. Preserve names, versions and acquisition times. The catalogue query requires no account information. With no end date it uses yesterday UTC. Inspect downloaded files offline with the following command.

```bash
python -m app.scripts.smos_catalog --inspect
```

The audit writes `metadata.json` beside the raw directory. It reports storage types, scale, fill, uncertainty and flag attributes when present, and counts finite CF-decoded optical thickness values inside the box before quality screening. The box includes ocean. Inspect the processor-specific data dictionary, retrieval status and flag meanings before applying any masks. A single file can reveal the format but cannot establish national coverage, composite quality or historical receipt. Keep raw swaths outside the reviewed VOD cache. This audit never publishes FOPI.

Only reviewed upstream NetCDF composites may enter `AMP_PRODUCT_DIR/vod/*.nc`. Require dimensionless physical `vod` with units `1` and integer mask `qa_pass` (1 accepted, 0 excluded) on the same regular 0.5° `latitude,longitude` coordinates. Required attributes are `source="ESA SMOS 2LSM"`, `processing_version`, `qa_method`, `window_method`, `observation_id` and offset-aware `start_utc ≤ end_utc ≤ available_utc ≤ ingested_utc ≤ issue_utc`. Track actual release and receipt independently. Use a documented causal composite with no future samples. A centered observation window may only be used after its entire period and delivery. A processor change requires review.

1. Obtain a real archived case with this schema, `issue_utc`, `reference_notebook` set to the full commit, collocated `fwi` and independent `notebook_score` on exactly the screened positive pairs. Verify original source and processing records separately. Run `python -m app.scripts.verify_vod_case case.nc review.json`. This compares the provided values within 1e−12 and records a case digest. The check cannot authenticate the provider or establish quality from self-reported metadata.
2. Only after review, select the protected report via `AMP_VOD_REVIEW` and set `AMP_VOD_MAX_AGE_HOURS` to an approved positive freshness limit based on observed delivery and validation. Without review the layer stays unavailable. No synthetic report qualifies. For automatic ingestion set `AMP_VOD_INPUT` to an atomically delivered, screened NetCDF file outside the cache. The publisher checks the approved processing profile, times, maximum age, grid and mask. It stamps actual receipt before issue. An identical composite retains its first receipt. Invalid delivery cannot displace a valid cached composite. Archive replay never ingests this path.
3. The latest eligible period is held fixed across all four dates. Age is issue time minus observation end. The AIFS adaptation uses nearest in-bounds 0.5° VOD with the coastal rule below for the reviewed baseline 700 profile. This adds no satellite detail. Record provenance, age, coverage over forecast land and coefficient version. Missing, late, stale or invalid VOD leaves FWI intact and FOPI unavailable. The API returns null scores and HTTP 503 for a wholly unavailable raster.

### Independent vegetation layers

LAI remains a separate display layer. The historical `fopi_lai_legacy` calculation is available only for offline comparisons. Its normalization and coefficients have no role in VOD processing.

[MODIS NDVI](https://developers.google.com/earth-engine/datasets/catalog/MODIS_061_MOD13Q1/) is a separate measure of vegetation greenness. Terra and Aqua each supply 16-day composites. Quality screening removes fill values, cloud, shadow, snow and water. Valid counts from −2000 to 10000 convert to physical values with a factor of 0.0001 applied once. Trends compare observations on common spatial support.

## Interpretation

Absolute FWI classes start at 0, 11.2, 21.3, 38, 50 and 70. FOPI display classes start at 0, 0.2, 0.4, 0.6 and 0.8. These boundaries lack local predictive validation.

Relative FWI uses monthly historical FWI percentiles P90, P95 and P99 at each reference cell. A region with a low historical baseline can exceed P95 at a lower FWI than a dry region. Unavailable or indistinguishable thresholds leave the relative class undefined.

District statistics use the spherical area of cells whose centres fall within the boundary. The alert rule requires adjacent cells and at least 10% of the area at or above the class. The lowest class also requires at least 90% coverage. These are operational criteria. Stale forecasts suppress alerts.

FIRMS detections and monthly fire climatology provide separate observational context. Satellite coverage, clouds and overpass times affect detection. The [DGM vigilance service](https://www.meteomadagascar.mg/vigilance/) remains the source of official warnings.

## Reconstructing a monthly reference from ERA5

The reference builder uses [ERA5 hourly single levels](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels) at 0.25° over 10–26° S and 43–51° E. The 1991–2020 baseline follows the [WMO standard normal period](https://extranet.wmo.int/edistrib_exped/grp_prs/_en/2011_2022_Archives/Archives%202021/16953-2021-S-CS-CMP-CLINO9120-en.pdf). The percentile choices and the one-year spin-up are application decisions. The reconstruction uses December 1989 for the first rainfall boundary, starts the moisture codes in January 1990 and carries them continuously through December 2020. The reference excludes 1990.

At 09 UTC the builder converts 2 m air and dew point temperatures from K to °C and uses the 10 m wind components in m/s. [ERA5 hourly precipitation](https://confluence.ecmwf.int/pages/viewpage.action?pageId=185086725) is in metres for the preceding hour. The daily rainfall in mm equals 1000 times the sum of totals ending at 10–23 UTC on the previous date and 00–09 UTC on the current date. ERA5-Land uses different accumulation conventions.

The command requires CDS access and acceptance of the dataset terms. It downloads one month per request and retains reduced monthly checkpoints. Repeating the command after an interruption reuses completed months.

```bash
python -m app.scripts.build_era5_reference
```

The default output is a separate reference.nc in the versioned ERA5 directory. Adding `--install` creates thresholds.nc only when absent. The next scheduled calculation reads the reference. The ERA5 source is recorded separately from the shared noon calculation method. Historical data based on daily extrema or annual code resets cannot be converted by relabelling.

P90, P95 and P99 require at least 500 valid daily FWI values and 90% completeness per grid cell and calendar month. The display uses the nearest historical cell and requires strictly increasing thresholds. AIFS and ERA5 have different model biases. Percentile exceedance frequencies and predictive skill require independent assessment across regions and seasons.
