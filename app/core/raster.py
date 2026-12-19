"""Leaflet image overlays are linear in Web Mercator, not geographic latitude."""

import base64
import io

import numpy as np
from PIL import Image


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
    buf = io.BytesIO()
    Image.fromarray(rgba).save(buf, format="PNG")
    return bounds, "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
