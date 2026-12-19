# Feux Météo Madagascar

Feux Météo combines weather forecasts, vegetation observations and satellite fire detections for Madagascar. The French interface supports comparisons by grid cell, district and protected area.

| Layer | Interpretation |
| --- | --- |
| FWI | Classic Canadian daily fire weather severity |
| FWI relatif | FWI compared with the historical distribution for the same location and month. Visible when a compatible reference covers the forecast |
| FOPI | Fire occurrence risk score derived from FWI and verified vegetation optical depth (VOD) |
| NDVI | Vegetation greenness and change between observation periods |
| FIRMS | Satellite detections during the past 24 hours |

The [scientific methodology](docs/fire_weather.md) describes input units, sampling, quality controls and limitations. The [Direction Générale de la Météorologie](https://www.meteomadagascar.mg/vigilance/) publishes official vigilance.

## Application structure

Flask serves maps and local summaries from a common forecast snapshot. Leaflet displays the raster and vector layers. Python modules handle meteorological processing, vegetation quality screening and scientific validation. The application requires separately provisioned datasets.

## Tests

The regression suite uses Python dependencies listed in `requirements.txt`. Some reference comparisons require local scientific fixtures.

```sh
python -m unittest discover -s tests
```
