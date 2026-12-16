"""Gunicorn's settings for Tug: gunicorn --config python:tug.gunicorn_config "tug.app:create_app()" """

from .conversation import patience_seconds

bind = "0.0.0.0:8080"
threads = 8
timeout = patience_seconds("tugWorker")
