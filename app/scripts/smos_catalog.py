"""Locate ESA Level 2 soil moisture NetCDF swaths and audit their VOD metadata.

Catalogue queries are public. Downloads stay in the user's authenticated browser.
This script neither issues forecasts nor certifies raw retrievals for FOPI.
"""

import argparse
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests
import xarray as xr

from app.core.products import DATA

PORTAL = "https://smos-diss.eo.esa.int"
SEARCH = PORTAL + "/socat/SMOS_Open/search"
PRODUCT = re.compile(
    r"SM_(?:OPER|REPR)_MIR_SMUDP2_(\d{8}T\d{6})_(\d{8}T\d{6})_(\d{3})_\d{3}_\d+\.nc"
)
URL = re.compile(
    re.escape(PORTAL) + r"/oads/data/SMOS_Open(?:_V\d+)?/" + PRODUCT.pattern
)
DAY = timedelta(days=1)
LAT, LON = "Latitude", "Longitude"
TAU = "Optical_Thickness_Nad"
FLAGS = ("Processing_Flags", "Science_Flags", "Confidence_Flags")
FIELDS = (LAT, LON, TAU, TAU + "_DQX", *FLAGS, "RFI_Prob")
ATTRS = (
    "units",
    "long_name",
    "_FillValue",
    "missing_value",
    "valid_range",
    "valid_min",
    "valid_max",
    "scale_factor",
    "add_offset",
    "flag_masks",
    "flag_values",
    "flag_meanings",
    "_Unsigned",
)


def parse_listing(text, end):
    """Require full ESA URLs and select the ten UTC acquisition dates ending on end."""
    files = set()
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = URL.fullmatch(line)
        if not match:
            raise ValueError("Unexpected catalogue response or product type")
        acquired = datetime.strptime(match[1], "%Y%m%dT%H%M%S").date()
        if end - 9 * DAY <= acquired <= end:
            files.add(line)
    if not files:
        raise ValueError("No matching SMOS NetCDF granules")
    return sorted(files, reverse=True)


def catalogue(end):
    fields = {
        "service": "SimpleOnlineCatalogue",
        "version": "1.0",
        "request": "search",
        "format": "text/plain",
        "pageCount": 100,
        "query.nativeProductFormat": "NetCDF Format",
        "query.footprint.minlat": -26,
        "query.footprint.maxlat": -10,
        "query.footprint.minlon": 43,
        "query.footprint.maxlon": 51,
        "query.beginAcquisition.start": (end - 9 * DAY).isoformat(),
        "query.beginAcquisition.stop": (end + DAY).isoformat(),
        "query.productType": "MIR_SMUDP2",
    }
    response = requests.post(SEARCH, data=fields, timeout=60, allow_redirects=False)
    if response.status_code != 200 or len(response.text.splitlines()) >= 100:
        raise ValueError("ESA search failed or returned a potentially truncated result")
    return parse_listing(response.text, end)


def write_listing(files, end, folder):
    (folder / "raw").mkdir(parents=True, exist_ok=True)
    path = folder / f"downloads-{end.isoformat()}.html"
    lines = [
        '<!doctype html><html lang="fr"><meta charset="utf-8"><meta name="referrer" content="no-referrer">',
        "<title>Madagascar · SMOS</title><style>body{font:17px system-ui;max-width:58rem;margin:3rem auto;padding:1rem;color:#193947} li{margin:.6rem 0} a{color:#005c98}a:visited{color:#744578} small{color:#485961}</style>",
        "<h1>Madagascar · SMOS niveau 2</h1>",
        f"<p>Du {end - 9 * DAY} au {end} UTC · {len(files)} fichiers NetCDF candidats · MIR_SMUDP2</p>",
        f'<p><a href="{PORTAL}/oads/access/" target="_blank" rel="noopener">Connexion ESA</a> dans ce navigateur. Enregistrer les fichiers .nc dans <code>data/smos/raw/</code> avec leur nom d’origine.</p>',
        "<small>Les heures sont en UTC. La présence dans le catalogue ne garantit pas que les observations sont utilisables sur terre.</small>",
    ]
    by_day = {}
    for url in files:
        match = URL.fullmatch(url)
        if not match:
            raise ValueError("Invalid ESA product link")
        start = datetime.strptime(match[1], "%Y%m%dT%H%M%S")
        by_day.setdefault(start.date(), []).append(
            f'<li><a href="{url}" target="_blank" rel="noopener">{start:%H:%M} · {url.rsplit("/", 1)[1]}</a></li>'
        )
    for i in range(10):
        day = end - i * DAY
        lines.append(f"<h3>{day}</h3><ul>")
        lines.extend(by_day.get(day, ["<li>Aucun fichier trouvé</li>"]))
        lines.append("</ul>")
    lines.append("</html>")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def inspect_swath(path):
    """Describe storage and decoded VOD over the regional box before applying QA."""
    match = PRODUCT.fullmatch(path.name)
    if not match:
        raise ValueError("Expected an original MIR_SMUDP2 .nc filename")
    with path.open("rb") as stream:
        magic = stream.read(8)
        if not (magic.startswith(b"CDF") or magic == b"\x89HDF\r\n\x1a\n"):
            raise ValueError("Not NetCDF. Check whether ESA returned a login page.")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with xr.open_dataset(path, decode_cf=False, engine="netcdf4") as raw:
        names = {name.lower(): name for name in raw.variables}
        available = {
            field: names[field.lower()] for field in FIELDS if field.lower() in names
        }
        missing = sorted(set(FIELDS) - available.keys())
        report = dict(
            file=path.name,
            sha256=digest,
            baseline=match[3],
            missing=missing,
            variables=sorted(raw.variables),
            fields={},
        )
        for field, key in available.items():
            var = raw[key]
            report["fields"][field] = dict(
                name=key,
                dtype=str(var.dtype),
                dims=list(var.dims),
                attributes={k: str(var.attrs[k]) for k in ATTRS if k in var.attrs},
            )
        if not {LAT, LON, TAU}.issubset(available):
            return report
        subset = raw[[available[k] for k in (LAT, LON, TAU)]]
        data = xr.decode_cf(subset, decode_times=False).load()
        lat, lon, tau = (data[available[field]] for field in (LAT, LON, TAU))
        if lat.dims != tau.dims or lon.dims != tau.dims:
            raise ValueError(
                "Unexpected swath geometry. Review the grid before processing."
            )
        region = (lat >= -26) & (lat <= -10) & (lon >= 43) & (lon <= 51)
        values = tau.values[region.values & np.isfinite(tau.values)]
        report.update(
            regional_points=int(region.sum()), finite_vod_before_qa=int(values.size)
        )
        if values.size:
            report["range_before_qa"] = [float(values.min()), float(values.max())]
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=DATA / "smos")
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=datetime.now(timezone.utc).date() - DAY,
    )
    parser.add_argument(
        "--inspect", action="store_true", help="Offline metadata audit only"
    )
    args = parser.parse_args()
    if not args.inspect:
        files = catalogue(args.end)
        print(write_listing(files, args.end, args.folder))
        print(len(files), "candidate swaths")
        return
    files = sorted((args.folder / "raw").glob("*.nc"))
    if not files:
        parser.error("No NetCDF files in the raw directory")
    reports = [inspect_swath(p) for p in files]
    dest = args.folder / "metadata.json"
    dest.write_text(json.dumps(reports, indent=2), encoding="utf-8")
    for entry in reports:
        print(
            entry["file"],
            "finite VOD before QA:",
            entry.get("finite_vod_before_qa", "unknown"),
            "missing fields:",
            entry["missing"],
        )
    print(dest)


if __name__ == "__main__":
    main()
