from flask import Flask, render_template

from app.config import Config
from app.scripts.climate_calc import preload_climate_data


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    @app.route("/")
    def index():
        return render_template("index.html", has_relative=has_relative_layer())

    with app.app_context():
        preload_climate_data(app.config["DATA_DIR"])

    from app.api.aifs_frcst import aifs_bp
    from app.api.climate import climate_bp
    from app.api.fire_indices import fire_indices_bp, has_relative_layer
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

    app.register_blueprint(ndvi_bp, url_prefix="/api/ndvi")

    @app.after_request
    def response_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    return app
