import argparse

from app.api.ndvi import download_and_save_ndvi, migrate

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["migrate", "download"])
    parser.add_argument("--as-of", help="Historical cutoff YYYY-MM-DD")
    args = parser.parse_args()
    if args.mode == "download":
        download_and_save_ndvi(args.as_of)
    else:
        migrate()
