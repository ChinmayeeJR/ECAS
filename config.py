"""ECAS configuration.

Database choice
---------------
ECAS defaults to SQLite (a single ACID-compliant file in ``instance/``) because an
exam cell is a single-institution, low-concurrency workload and SQLite enforces every
integrity rule ECAS relies on: FOREIGN KEY, UNIQUE, composite keys and CHECK
constraints.  All persistence goes through SQLAlchemy, so a multi-user production
deployment can switch to PostgreSQL (recommended) simply by setting ``DATABASE_URL``,
e.g. ``postgresql+psycopg://ecas:secret@localhost/ecas``.
"""
import os
import tempfile
from datetime import timedelta

from dotenv import load_dotenv

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me-ecas-secret")
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL",
        "sqlite:///" + os.path.join(BASE_DIR, "instance", "ecas.db").replace("\\", "/"),
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    INSTITUTION_NAME = os.environ.get("INSTITUTION_NAME", "ECAS")
    INSTITUTION_SHORT = os.environ.get("INSTITUTION_SHORT", "ECAS")

    # Session / cookie security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = None

    # Uploads
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # 8 MB
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "instance", "uploads")
    ALLOWED_IMPORT_EXTENSIONS = {"csv", "xlsx"}

    # Login throttling
    MAX_FAILED_LOGINS = 5
    LOCKOUT_MINUTES = 10

    ITEMS_PER_PAGE = 25


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    WTF_CSRF_ENABLED = False
    SECRET_KEY = "test-secret"
    MAX_FAILED_LOGINS = 3
    UPLOAD_FOLDER = os.path.join(tempfile.gettempdir(), "ecas-test-uploads")
