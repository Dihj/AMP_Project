import os
from app import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    host = os.environ.get("HOST", "127.0.0.1")
    debug = host in ("127.0.0.1", "::1", "localhost") and os.environ.get(
        "FLASK_DEBUG", "false"
    ).strip().lower() in ("1", "true", "yes")

    app.run(host=host, port=port, debug=debug)
