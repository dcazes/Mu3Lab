"""Immich's steps for Mu3Lab's automations (ctl/automations): where the person's newest photos were
taken, read with their own Immich key."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from ctl.home.app_widgets import WidgetContext

CONNECTOR = "immich-photo-manager"
KEY_ENV = "IMMICH_API_KEY"


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def far_away(ctx: WidgetContext, home: tuple[float, float], km: float, days: int = 3) -> list[dict[str, Any]]:
    """Places (by city) more than ``km`` from home where photos were taken in the last few days."""
    headers = {"x-api-key": ctx.own_credentials(CONNECTOR).get(KEY_ENV, "")}
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    reply = (
        ctx.request(
            "POST", "/api/search/metadata", headers=headers, json={"takenAfter": since, "withExif": True, "size": 500}
        )
        or {}
    )
    places: dict[str, dict[str, Any]] = {}
    for asset in (reply.get("assets") or {}).get("items") or []:
        exif = asset.get("exifInfo") or {}
        if exif.get("latitude") is None or exif.get("longitude") is None:
            continue
        if _km(home, (float(exif["latitude"]), float(exif["longitude"]))) < km:
            continue
        city = str(exif.get("city") or exif.get("state") or exif.get("country") or "Somewhere new")
        taken = str(asset.get("localDateTime") or asset.get("fileCreatedAt") or "")[:10]
        place = places.setdefault(
            city, {"city": city, "country": str(exif.get("country") or ""), "count": 0, "first": taken, "last": taken}
        )
        place["count"] += 1
        place["first"], place["last"] = min(place["first"], taken), max(place["last"], taken)
    return [place for place in places.values() if place["count"] >= 3]
