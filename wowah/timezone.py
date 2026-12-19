"""Reports and days use the player's local time: Central European Time by default (WOWAH_TZ to change)."""

import os
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("WOWAH_TZ", "Europe/Berlin"))


def local(when: datetime) -> datetime:
    return when.astimezone(TZ)


def stamp(when: datetime | None = None) -> str:
    """e.g. '2026-12-19 21:05 CET'"""
    return local(when or datetime.now(TZ)).strftime("%Y-%m-%d %H:%M %Z")
