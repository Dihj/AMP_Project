# app/__init__.py
import os

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")
os.environ.setdefault("NUMBA_CACHE_DIR", "/tmp/numba-cache")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp")

import traceback

from flask import Flask, jsonify, render_template

from app.config import Config
from app.scripts.climate_calc import preload_climate_data
from app.scripts.spatial_calc import get_geojson_from_shapefile


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    @app.route("/")
    def index():
        return render_template("index.html")

    # Preload datasets into RAM
    with app.app_context():
        preload_climate_data(app.config["DATA_DIR"])

    # Import and register Flask Blueprints
    from app.api.aifs_frcst import aifs_bp
    from app.api.climate import climate_bp
    from app.api.fire_indices import fire_indices_bp
    from app.api.firms import firms_bp
    from app.api.forecast import forecast_bp
    from app.api.ndvi import ndvi_bp
    from app.api.spatial import spatial_bp

    app.register_blueprint(spatial_bp)
    app.register_blueprint(climate_bp)
    app.register_blueprint(firms_bp)
    app.register_blueprint(aifs_bp, url_prefix="/api/forecast")
    app.register_blueprint(fire_indices_bp)
    app.register_blueprint(forecast_bp)

    # Register NDVI with prefix so endpoint is GET /api/ndvi/plot
    app.register_blueprint(ndvi_bp, url_prefix="/api/ndvi")

    # Serve GeoJSON from /data/shapefile/
    @app.route("/api/shapefile/<layer_key>")
    def serve_shapefile(layer_key):
        try:
            data_dir = app.config.get("DATA_DIR", "./data/")
            geojson = get_geojson_from_shapefile(layer_key, base_dir=data_dir)
            return jsonify(geojson)
        except Exception as e:
            print(f"\n[ERROR] Failed to load shapefile '{layer_key}':")
            traceback.print_exc()
            return jsonify({"error": str(e)}), 400

    return app
