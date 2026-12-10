"""Settings for a local, single-user app. It binds to localhost and keeps no database of its own:
all state lives in the engine's SQLite store. Secrets come from environment variables only."""
import os
import secrets
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
REPO = BASE_DIR.parent
ENGINE = REPO / "engine"
if str(ENGINE) not in sys.path:  # the engine is imported directly, no install step
    sys.path.insert(0, str(ENGINE))

DATA_DIR = Path(os.environ.get("MIGRATEOS_DATA", ENGINE / "data")).resolve()
WEB_DIST = REPO / "web" / "dist"

# A fresh key per process is fine: nothing signed outlives the server except the CSRF cookie.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or secrets.token_urlsafe(50)
DEBUG = os.environ.get("MIGRATEOS_DEBUG", "1") == "1"
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("MIGRATEOS_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
_web = os.environ.get("MIGRATEOS_WEB_PORT", "5180")
CSRF_TRUSTED_ORIGINS = [f"http://localhost:{_web}", f"http://127.0.0.1:{_web}"]

INSTALLED_APPS = ["api"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
X_FRAME_OPTIONS = "SAMEORIGIN"  # the report preview is shown in a same-origin frame
ROOT_URLCONF = "migrateos_server.urls"
WSGI_APPLICATION = "migrateos_server.wsgi.application"
DATABASES = {}
USE_TZ = True
TEMPLATES = []
LOGGING = {"version": 1, "disable_existing_loggers": False,
           "handlers": {"console": {"class": "logging.StreamHandler"}},
           "loggers": {"api": {"handlers": ["console"], "level": "INFO"}}}
