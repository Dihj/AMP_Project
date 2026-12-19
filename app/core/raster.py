"""Leaflet image overlays are linear in Web Mercator, not geographic latitude."""

import base64
import io
from functools import lru_cache

import numpy as np
from PIL import Image
from rasterio.features import geometry_mask
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds

from app.core.products import DATA


@lru_cache(maxsize=1)
def coastline_mask(west, south, east, north, height, width):
    """Intersect the displayed national raster with the district polygons in Leaflet CRS."""
    import geopandas as gpd

    districts = gpd.read_file(DATA / "shapefile/districtMdg.shp", columns=[])
    if districts.crs is None:
        districts = districts.set_crs(4326)
    polygons = districts.geometry.make_valid().to_crs(3857)
    extent = transform_bounds(4326, 3857, west, south, east, north)
    return geometry_mask(
        polygons, (height, width), from_bounds(*extent, width, height), invert=True
    )


def overlay(field, cmap, norm):
    lat, lon = field.latitude.values, field.longitude.values
    dy, dx = lat[0] - lat[1], lon[1] - lon[0]
    north, south = lat[0] + dy / 2, lat[-1] - dy / 2
    bounds = [[float(south), float(lon[0] - dx / 2)], [float(north), float(lon[-1] + dx / 2)]]
    scale = min(6, 2600 / max(field.shape))
    h, w = round(len(lat) * scale), round(len(lon) * scale)
    top, bottom = np.arcsinh(np.tan(np.radians([north, south])))
    projected = top + (bottom - top) * (np.arange(h) + 0.5) / h
    y = np.degrees(np.arctan(np.sinh(projected)))
    rows = np.clip(((north - y) / dy).astype(int), 0, len(lat) - 1)
    cols = ((np.arange(w) + 0.5) * len(lon) / w).astype(int)
    pixels = field.values[np.ix_(rows, cols)]
    rgba = cmap(norm(np.ma.masked_invalid(pixels)), bytes=True)
    # Clip the common 0.05-degree national grid at PNG resolution. Do not
    # extend data into pixels whose original grid cell lacks a land centre.
    if field.shape == (321, 161) and np.allclose(
        [lat[0], lat[-1], lon[0], lon[-1]], [-10, -26, 43, 51]
    ):
        inside = coastline_mask(bounds[0][1], south, bounds[1][1], north, h, w)
        rgba[~inside, 3] = 0
    buf = io.BytesIO()
    Image.fromarray(rgba).save(buf, format="PNG")
    return bounds, "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
