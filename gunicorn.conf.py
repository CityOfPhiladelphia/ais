"""Gunicorn server configuration for AIS API (EKS-optimized)."""

import gc
import os

bind = os.environ.get("GUNICORN_BIND", "0.0.0.0:8080")
workers = int(os.environ.get("GUNICORN_WORKERS", "1"))
threads = int(os.environ.get("GUNICORN_THREADS", "2"))
worker_class = os.environ.get("GUNICORN_WORKER_CLASS", "gthread")
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))
preload_app = os.environ.get("GUNICORN_PRELOAD", "true").lower() not in (
    "false",
    "0",
    "no",
)

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")


def when_ready(server):
    """Freeze preloaded objects (e.g. Passyunk lookup tables) before fork.

    Prevents Python's cyclic GC from dirtying shared copy-on-write memory pages
    across Gunicorn workers.
    """
    if preload_app:
        gc.collect()
        gc.freeze()


def post_fork(server, worker):
    """Ensure each forked worker starts with a fresh SQLAlchemy connection pool."""
    if preload_app:
        from ais import app, app_db

        with app.app_context():
            app_db.engine.dispose()
