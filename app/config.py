import os


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY") or None
    DATA_DIR = os.environ.get("DATA_DIR", "./data")
