from flask import Blueprint, current_app, jsonify

from app.scripts.spatial_calc import get_geojson_from_shapefile

spatial_bp = Blueprint("spatial", __name__, url_prefix="/api/shapefile")


@spatial_bp.route("/<layer_key>")
def serve_shapefile(layer_key):
    if layer_key not in ("PA", "districtMdg"):
        return jsonify(error="Couche inconnue"), 400
    try:
        data_dir = current_app.config.get("DATA_DIR", "./data/")
        return jsonify(get_geojson_from_shapefile(layer_key, base_dir=data_dir))
    except Exception:
        current_app.logger.exception("Spatial layer unavailable")
        return jsonify(error="Couche indisponible"), 503
