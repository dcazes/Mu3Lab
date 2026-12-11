"""Seerr's steps for Mu3Lab's automations (ctl/automations): films and shows someone asked for that are
now ready to watch, with who asked (their Seerr account's email)."""

from __future__ import annotations

from typing import Any

from python_overseerr import MediaStatus, OverseerrClient, OverseerrError, RequestSortStatus

from ctl.home.app_widgets import WidgetContext, WidgetError, run

KEY_ENV = "SEERR_API_KEY"


async def _ready(ctx: WidgetContext) -> list[dict[str, Any]]:
    key = ctx.env().get(KEY_ENV, "")
    if not key:
        raise WidgetError("Seerr's API key is missing; reinstall Seerr from its page in Apps.")
    client = OverseerrClient("127.0.0.1", ctx.app.manifest.service.local_port, key, ssl=False)
    try:
        found = []
        for request in (await client.get_requests(sort=RequestSortStatus.MODIFIED))[:50]:
            if request.media.status != MediaStatus.AVAILABLE:
                continue
            title = ""
            try:
                kind = "movie" if str(request.media.media_type.value) == "movie" else "tv"
                info = ctx.get(f"/api/v1/{kind}/{request.media.tmdb_id}", headers={"X-Api-Key": key}) or {}
                title = str(info.get("title") or info.get("name") or "")
            except WidgetError:
                pass
            found.append(
                {
                    "id": str(request.id),
                    "title": title or "Something you asked for",
                    "email": str(getattr(request.requested_by, "email", "") or "").lower(),
                }
            )
        return found
    except OverseerrError:
        raise WidgetError("Seerr did not give its requests.") from None
    finally:
        await client.close()


def ready(ctx: WidgetContext) -> list[dict[str, Any]]:
    return run(_ready(ctx))
