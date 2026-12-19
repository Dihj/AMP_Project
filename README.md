# Madagascar fire weather monitoring

Flask and Leaflet application with a scheduled AIFS and MODIS processing job.
The French forecast views read the same versioned NetCDF snapshot.
The numerical forecasts and detections are decision support. Consult [DGM](https://www.meteomadagascar.mg/vigilance/) for official vigilance.

- [Scientific assessment, corrections, case studies and references](docs/fire_weather.md)
- [Setup, regeneration, deployment and rollback](docs/operations.md)
- [National, province and district comparisons](docs/fire_comparison.csv)
- [Daily AIFS replay](docs/replay.csv) and [2024 historical detection analysis](docs/detections_2024.json)

Run from the repository root with the project environment. The large data directory is excluded from Git.
A fresh checkout needs the source datasets and a state reconstruction before the forecast routes can serve data.

```bash
source venv/bin/activate
python -m unittest discover -s tests -v
python run.py
```
