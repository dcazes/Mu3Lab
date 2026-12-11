"""The photo inbox: a photo of a receipt, groceries or a product label, read by the household's vision
model (``mu3lab-vision``: the chat model when it can see), and turned into steps in the right apps.

A receipt can be filed in Paperless, added to Actual Budget and its items put in Grocy; groceries go to
Grocy; a product label becomes a HomeBox item with its warranty. Each step is a proposal (Ask me first,
as every automation), and the photo is kept until the last step for it is added or skipped.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from ctl.automations.engine import Automation, AutomationError, Proposal, Run, offer
from ctl.home.widget_fields import Field
from ctl.host.runtime import RuntimePaths

MAX_PHOTO = 12 * 1024 * 1024
KINDS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic"}
READ_SECONDS = 180
PROMPT = (
    "Look at this photo and reply with JSON only, no other words. Decide what it shows: "
    '"receipt" (a shop receipt), "groceries" (food or household goods just bought), "product" (a product, '
    'its label or a warranty card) or "other". Then fill what you can read: {"kind": "...", "store": "...", '
    '"date": "YYYY-MM-DD", "total": 0.0, "items": [{"name": "...", "quantity": 1}], "product": {"name": "...", '
    '"brand": "...", "model": "...", "serial": "...", "warranty_until": "YYYY-MM-DD"}}. Use null for anything '
    'you cannot read. Item names short and plain, like "Milk" or "Bananas".'
)


def _folder(paths: RuntimePaths) -> Path:
    return paths.state / "automations" / "photos"


def _read(image: bytes, media_type: str, uid: str, paths: RuntimePaths) -> dict[str, Any]:
    from ctl.ai.local_models import VISION_ALIAS, vision
    from ctl.home.home_widgets import model_proxy

    if not vision(paths)["source"]:
        raise AutomationError(
            "No model here can read photos yet. Choose Gemma 4 in Settings > Chat and models, or allow AI providers."
        )
    proxy, base, master = model_proxy(paths)
    picture = f"data:{media_type};base64,{base64.b64encode(image).decode()}"
    try:
        response = httpx.post(
            f"{base}/v1/chat/completions",
            headers={"Authorization": f"Bearer {master}"},
            json={
                "model": VISION_ALIAS,
                "user": uid,
                "max_tokens": 800,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": PROMPT},
                            {"type": "image_url", "image_url": {"url": picture}},
                        ],
                    }
                ],
            },
            timeout=READ_SECONDS,
        )
    except httpx.HTTPError:
        raise AutomationError(f"{proxy.manifest.name} did not answer; check it is running in Apps.") from None
    if not response.is_success:
        raise AutomationError(f"The vision model did not read the photo (HTTP {response.status_code}).")
    try:
        text = str(response.json()["choices"][0]["message"]["content"] or "")
        found = re.search(r"\{.*\}", text, re.S)
        reply = json.loads(found.group(0)) if found else {}
    except (KeyError, IndexError, TypeError, ValueError):
        reply = {}
    return reply if isinstance(reply, dict) else {}


def _items(reply: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for item in reply.get("items") or []:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            continue
        try:
            quantity = max(1, int(float(item.get("quantity") or 1)))
        except (TypeError, ValueError):
            quantity = 1
        found.append({"name": str(item["name"]).strip()[:60], "quantity": quantity})
    return found[:40]


def proposals(reply: dict[str, Any], photo: str, settings: dict[str, Any]) -> list[Proposal]:
    """The steps a read photo leads to, by what it shows and what the person switched on."""
    kind = str(reply.get("kind") or "other")
    store = str(reply.get("store") or "").strip()[:80]
    items = _items(reply)
    named = ", ".join(item["name"] for item in items[:4]) + ("…" if len(items) > 4 else "")
    found: list[Proposal] = []
    if kind == "receipt":
        at = f" from {store}" if store else ""
        if settings.get("paperless", True):
            found.append(
                Proposal(
                    f"{photo}:paperless",
                    f"File the receipt{at} in Paperless",
                    data={"step": "paperless", "photo": photo, "title": f"Receipt{at}"},
                )
            )
        raw_total = reply.get("total")
        try:
            total = round(float(raw_total), 2) if raw_total is not None else None
        except (TypeError, ValueError):
            total = None
        if total and settings.get("budget", True):
            found.append(
                Proposal(
                    f"{photo}:budget",
                    f"Add {total:,.2f}{at} to Actual Budget",
                    data={
                        "step": "budget",
                        "photo": photo,
                        "amount": total,
                        "payee": store,
                        "date": str(reply.get("date") or ""),
                    },
                )
            )
    if kind in ("receipt", "groceries") and items and settings.get("stock", True):
        found.append(
            Proposal(
                f"{photo}:stock",
                f"Add {len(items)} to Grocy: {named}",
                data={"step": "stock", "photo": photo, "items": items},
            )
        )
    product = reply.get("product")
    if not isinstance(product, dict):
        product = {}
    if kind == "product" and product.get("name") and settings.get("things", True):
        until = str(product.get("warranty_until") or "")
        found.append(
            Proposal(
                f"{photo}:things",
                f"Add {product['name']} to HomeBox" + (f", warranty until {until}" if until else ""),
                data={"step": "things", "photo": photo, "product": product},
            )
        )
    return found


def _photo(run: Run, name: str) -> tuple[bytes, str]:
    if not re.fullmatch(r"[a-f0-9]{16}\.(jpg|png|webp|heic)", name):
        raise AutomationError("That photo is gone.")
    path = _folder(run.paths) / run.uid / name
    if not path.is_file():
        raise AutomationError("That photo is gone; send it again.")
    return path.read_bytes(), next(kind for kind, ending in KINDS.items() if name.endswith(ending))


def _apply(run: Run, data: dict[str, Any]) -> str:
    step = data.get("step")
    if step == "paperless":
        image, media_type = _photo(run, str(data.get("photo")))
        run.step("documents", "upload")(image, str(data.get("photo")), media_type, str(data.get("title") or "Receipt"))
        return "Filed in Paperless"
    if step == "budget":
        when = str(data.get("date") or "")
        try:
            day = date.fromisoformat(when[:10])
        except ValueError:
            day = date.today()
        account = run.step("budget", "add_bill")(
            float(data["amount"]), str(data.get("payee") or ""), day, "Receipt photo"
        )
        return f"Added to {account} in Actual Budget"
    if step == "stock":
        return run.step("inventory", "add_items")(list(data.get("items") or []))
    if step == "things":
        return run.step("home_inventory", "add_item")(dict(data.get("product") or {}))
    raise AutomationError("Mu3Lab does not know that step.")


PHOTOS = Automation(
    id="photos",
    title="Photo inbox",
    sentence="Send a photo of a receipt, your groceries or a product label, and Mu3Lab files it in the right apps.",
    needs=(),
    find=lambda run: [],
    apply=_apply,
    fields=(
        Field("paperless", "switch", "File receipts in Paperless", default=True),
        Field("budget", "switch", "Add receipts to Actual Budget", default=True),
        Field("stock", "switch", "Add what was bought to Grocy", default=True),
        Field("things", "switch", "Add products to HomeBox with their warranty", default=True),
    ),
)


def send(person: dict[str, Any], image: bytes, media_type: str, paths: RuntimePaths = RuntimePaths()) -> dict[str, Any]:
    """Read one photo and offer (or do) its steps. Returns what it saw and what happened."""
    if media_type not in KINDS:
        raise AutomationError("Send a photo (JPEG, PNG, WebP or HEIC).")
    if not image or len(image) > MAX_PHOTO:
        raise AutomationError("That photo is empty or too large (12 MB at most).")
    reply = _read(image, media_type, str(person["uid"]), paths)
    name = f"{secrets.token_hex(8)}.{KINDS[media_type]}"
    from ctl.automations.engine import _record, _settings

    settings = _settings(PHOTOS, _record(str(person["uid"]), paths))
    found = proposals(reply, name, settings)
    if not found:
        return {"kind": str(reply.get("kind") or "other"), "message": "Nothing to file from that photo."}
    # shortcut: photos stay in the person's folder after their steps are added or skipped; clear old
    # ones once people send many (a month is plenty to file a receipt).
    folder = _folder(paths) / str(person["uid"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(image)
    return {"kind": str(reply.get("kind") or "other"), "message": offer(person, PHOTOS, found, paths=paths)}
