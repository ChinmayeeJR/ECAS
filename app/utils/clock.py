"""Naive-UTC timestamps (stored without tzinfo, as SQLite has no timezone type)."""
from datetime import datetime, timezone


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)
