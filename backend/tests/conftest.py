"""Shared pytest fixtures and environment setup."""

import os
import pathlib

os.environ.setdefault("SECRET_KEY", "a" * 64)
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")

# The FastAPI app mounts static directories at import time; ensure they exist.
for _dir in ("uploads", "logs"):
    pathlib.Path(_dir).mkdir(exist_ok=True)
