"""Firestore access for ``abroadUniversities`` (doc id = slug).

The whole collection is small (≈465 docs), so public reads load it once per instance and filter in memory;
the copy is kept for ``ABROAD_CACHE_SECONDS`` (default 300) and dropped on any admin write in this instance.
Every field is read defensively: documents may have been written by the seed, by an admin or by an older
version, so anything missing or of the wrong type falls back to an empty value instead of failing.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

from api.db import SafeFirestore
from api.db.firebase import DB_TIMEOUT

from .models import COUNTRY_NAMES, GALLERY_MAX

COLLECTION = "abroadUniversities"
log = logging.getLogger(__name__)


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------- defensive readers
def _str(value: Any, limit: int = 5000) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()[:limit]
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v.strip() for v in value if isinstance(v, str) and v.strip()]


def _image(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    url = _str(value.get("url"), 600)
    if not url or not url.startswith("https://"):
        return None
    out = {key: _str(value.get(key), 600) for key in
           ("thumbUrl", "source", "credit", "license", "licenseUrl", "sourceUrl", "caption")}
    out.update({"url": url, "width": _int(value.get("width")), "height": _int(value.get("height"))})
    return out


def _ranking(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    source, rank, year = _str(value.get("source"), 80), _int(value.get("rank")), _int(value.get("year"))
    if source and rank and rank >= 1 and year and 1990 <= year <= 2100:
        return {"source": source, "rank": rank, "year": year}
    return None


def _routes(value: Any) -> list[dict[str, Any]]:
    out = []
    for route in value if isinstance(value, list) else []:
        if isinstance(route, dict) and route.get("type") in ("direct", "pathway", "online", "india"):
            out.append({"type": route["type"], "via": _str(route.get("via"), 160), "levels": _str_list(route.get("levels"))})
    return out


def _text_source(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not _str(value.get("name")) or not _str(value.get("url")):
        return None
    return {k: _str(value.get(k), 600) for k in ("name", "url", "license", "licenseUrl")}


def _data_sources(value: Any) -> list[dict[str, Any]]:
    out = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict) and _str(item.get("kind")) and _str(item.get("name")):
            out.append({k: _str(item.get(k), 600) for k in ("kind", "name", "url", "license", "retrievedAt")})
    return out


def normalize(slug: str, data: dict[str, Any]) -> dict[str, Any]:
    """Full, type-safe view of one stored document (admin shape; public views drop some keys)."""
    country = data.get("country") if data.get("country") in COUNTRY_NAMES else "other"
    routes = _routes(data.get("routes"))
    gallery = [img for img in map(_image, data.get("gallery") if isinstance(data.get("gallery"), list) else [])
               if img][:GALLERY_MAX]
    logo = _image(data.get("logo"))
    return {
        "slug": slug,
        "seedSlug": _str(data.get("seedSlug"), 160) or slug,
        "name": _str(data.get("name"), 200) or slug,
        "country": country,
        "countryName": COUNTRY_NAMES.get(country, "Other"),
        "city": _str(data.get("city"), 120),
        "campuses": _str_list(data.get("campuses")),
        "levels": _str_list(data.get("levels")),
        "routes": routes,
        "routeTypes": list(dict.fromkeys(r["type"] for r in routes)),
        "ranking": _ranking(data.get("ranking")),
        "coverImage": _image(data.get("coverImage")),
        "logo": logo,
        "logoUrl": logo["url"] if logo else None,
        "gallery": gallery,
        "description": _str(data.get("description")),
        "descriptionSource": _text_source(data.get("descriptionSource")),
        "website": _str(data.get("website"), 300),
        "founded": _int(data.get("founded")),
        "tuitionUsdApprox": _int(data.get("tuitionUsdApprox")),
        "dataSources": _data_sources(data.get("dataSources")),
        "updatedAt": _str(data.get("updatedAt"), 40),
        "createdAt": _str(data.get("createdAt"), 40),
        "updatedBy": _str(data.get("updatedBy"), 200),
        "active": data.get("active") is not False,
        "wikidataId": _str(data.get("wikidataId"), 20),
        "adminEdited": _str_list(data.get("adminEdited")),
    }


# ---------------------------------------------------------------- cached collection
_lock = threading.Lock()
_cache: tuple[float, list[dict[str, Any]]] | None = None
_last_good: list[dict[str, Any]] | None = None  # survives invalidate(); used only when a read fails


def _ttl() -> float:
    try:
        return max(0.0, float(os.getenv("ABROAD_CACHE_SECONDS", "300")))
    except ValueError:
        return 300.0


def _read_all(db: SafeFirestore) -> list[dict[str, Any]]:
    rows = []
    for snap in db.collection(COLLECTION).stream(timeout=DB_TIMEOUT):
        data = snap.to_dict() if hasattr(snap, "to_dict") else None
        if isinstance(data, dict):
            rows.append(normalize(snap.id, data))
    return rows


def all_universities(db: SafeFirestore) -> list[dict[str, Any]]:
    """Every document, normalized (active and inactive). Cached per instance.

    A Firestore stream can fail mid-read (network blips; some google-cloud-firestore versions also crash in
    their own retry path). Read once more, then fall back to the last good copy so the public pages keep
    working; only when this instance has never read the collection does the error reach the caller.
    """
    global _cache, _last_good
    with _lock:
        if _cache is not None and time.monotonic() - _cache[0] < _ttl():
            return _cache[1]
    try:
        rows = _read_all(db)
    except Exception as first:  # noqa: BLE001 - any read failure gets one retry
        log.warning("abroadUniversities read failed (%s: %s); retrying once", type(first).__name__, first)
        try:
            rows = _read_all(db)
        except Exception:
            with _lock:
                if _last_good is not None:
                    log.exception("abroadUniversities read failed twice; serving the last good copy")
                    return _last_good
            raise
    with _lock:
        _cache = (time.monotonic(), rows)
        _last_good = rows
    return rows


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def get_raw(db: SafeFirestore, slug: str) -> dict[str, Any] | None:
    snap = db.collection(COLLECTION).document(slug).get(timeout=DB_TIMEOUT)
    if not snap.exists:
        return None
    data = snap.to_dict()
    return data if isinstance(data, dict) else {}


def put_raw(db: SafeFirestore, slug: str, data: dict[str, Any]) -> None:
    db.collection(COLLECTION).document(slug).set(data, timeout=DB_TIMEOUT)
    invalidate()


def delete_raw(db: SafeFirestore, slug: str) -> None:
    db.collection(COLLECTION).document(slug).delete(timeout=DB_TIMEOUT)
    invalidate()
