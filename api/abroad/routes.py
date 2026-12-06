"""Study-abroad universities: public list/detail/countries + admin editing and image upload.

Contract: docs/api-reference.md -> "Abroad universities". Data: ``abroadUniversities/{slug}`` (seeded by
``scripts/abroad/seed_universities.py``, edited here). Public responses are edge-cacheable; admin ones are not.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import ValidationError

from api.auth import CurrentAdmin
from api.db import SafeFirestore, get_db

from . import media, store
from .admin_roles import abroad_admin
from .models import (
    COUNTRY_NAMES, GALLERY_MAX, SLUG_MAX, SLUG_RE, Country, CountryList, DeleteOut, Image, ImageKind,
    ImageSource, ImageUploadOut, Level, RouteType, UniversityAdmin, UniversityAdminList, UniversityAdminSummary,
    UniversityDetail, UniversityList, UniversitySummary, UniversityWrite,
)

router = APIRouter(prefix="/api/v1/abroad", tags=["abroad"])

PUBLIC_CACHE = "public, max-age=60, s-maxage=300, stale-while-revalidate=600"
NO_STORE = "no-store"
SUMMARY_KEYS = tuple(UniversitySummary.model_fields)
DETAIL_KEYS = tuple(UniversityDetail.model_fields)
ADMIN_KEYS = tuple(UniversityAdmin.model_fields)
ADMIN_SUMMARY_KEYS = tuple(UniversityAdminSummary.model_fields)


def _public_rows(db: SafeFirestore) -> list[dict[str, Any]]:
    """Active universities in a country the website knows (others stay admin-only)."""
    return [row for row in store.all_universities(db) if row["active"] and row["country"] in COUNTRY_NAMES]


def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: row.get(key) for key in keys if key in row}


def _valid_slug(slug: str) -> bool:
    return len(slug) <= SLUG_MAX and bool(SLUG_RE.match(slug))


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def _matches(row: dict[str, Any], words: list[str]) -> bool:
    hay = " ".join(_words(" ".join([row["name"], row["seedSlug"], row.get("city") or "", *row["campuses"]])))
    return all(word in hay for word in words)


def _sort_key(row: dict[str, Any], sort: str) -> tuple[Any, ...]:
    if sort == "name":
        return (row["name"].casefold(), row["slug"])
    rank = (row.get("ranking") or {}).get("rank") or 10**6
    return (rank, 0 if row.get("coverImage") else 1, row["name"].casefold(), row["slug"])


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o:{offset}".encode()).decode().rstrip("=")


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raw = ""
    if not re.fullmatch(r"o:\d{1,6}", raw):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid cursor.")
    return int(raw[2:])


def _filtered(rows: list[dict[str, Any]], country: str | None, q: str | None, level: str | None,
              route: str | None, sort: str) -> list[dict[str, Any]]:
    words = _words(q or "")
    out = [
        row for row in rows
        if (country is None or row["country"] == country)
        and (level is None or level in row["levels"])
        and (route is None or route in row["routeTypes"])
        and (not words or _matches(row, words))
    ]
    out.sort(key=lambda row: _sort_key(row, sort))
    return out


def _page(rows: list[dict[str, Any]], limit: int, cursor: str | None, keys: tuple[str, ...]) -> dict[str, Any]:
    offset = _decode_cursor(cursor)
    page = rows[offset:offset + limit]
    more = offset + limit < len(rows)
    return {"items": [_pick(row, keys) for row in page], "total": len(rows),
            "nextCursor": _encode_cursor(offset + limit) if more else None}


# ---------------------------------------------------------------- public
@router.get("/universities", response_model=UniversityList)
def list_universities(
    response: Response,
    country: Country | None = None,
    q: str | None = Query(default=None, max_length=100, description="words in name, city or campus"),
    level: Level | None = None,
    route: RouteType | None = None,
    sort: Literal["featured", "name"] = "featured",
    limit: int = Query(default=24, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=40),
    db: SafeFirestore = Depends(get_db),
) -> dict[str, Any]:
    rows = _public_rows(db)
    result = _page(_filtered(rows, country, q, level, route, sort), limit, cursor, SUMMARY_KEYS)
    response.headers["Cache-Control"] = PUBLIC_CACHE
    return result


@router.get("/countries", response_model=CountryList)
def list_countries(response: Response, db: SafeFirestore = Depends(get_db)) -> dict[str, Any]:
    rows = _public_rows(db)
    counts = {cid: 0 for cid in COUNTRY_NAMES}
    for row in rows:
        if row["country"] in counts:
            counts[row["country"]] += 1
    response.headers["Cache-Control"] = PUBLIC_CACHE
    return {"countries": [{"id": cid, "name": COUNTRY_NAMES[cid], "count": n} for cid, n in counts.items()],
            "total": sum(counts.values())}


@router.get("/universities/{slug}", response_model=UniversityDetail)
def get_university(
    slug: str,
    response: Response,
    country: Country | None = Query(default=None, description="disambiguates a website slug used in two countries"),
    db: SafeFirestore = Depends(get_db),
) -> dict[str, Any]:
    if not _valid_slug(slug):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "University not found.")
    rows = _public_rows(db)
    found = [row for row in rows if row["slug"] == slug and (country is None or row["country"] == country)]
    if not found:  # the website's own slug (seedSlug), e.g. "le-cordon-bleu" + country
        found = [row for row in rows if row["seedSlug"] == slug and (country is None or row["country"] == country)]
    if len(found) > 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "This slug exists in several countries; pass ?country=.")
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "University not found.")
    response.headers["Cache-Control"] = PUBLIC_CACHE
    return _pick(found[0], DETAIL_KEYS)


# ---------------------------------------------------------------- admin
def _admin_slug(slug: str) -> str:
    if not _valid_slug(slug):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Slug must be lowercase letters, digits and hyphens (≤120).")
    return slug


def _require_existing(db: SafeFirestore, slug: str) -> dict[str, Any]:
    data = store.get_raw(db, slug)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "University not found.")
    return data


def _stamp(doc: dict[str, Any], admin: CurrentAdmin, edited: set[str]) -> dict[str, Any]:
    previous = doc.get("adminEdited") if isinstance(doc.get("adminEdited"), list) else []
    doc["adminEdited"] = sorted({f for f in previous if isinstance(f, str)} | edited)
    doc["updatedAt"] = store.utcnow_iso()
    doc["updatedBy"] = admin.admin_id
    return doc


@router.get("/admin/universities", response_model=UniversityAdminList)
def admin_list_universities(
    response: Response,
    country: Country | None = None,
    q: str | None = Query(default=None, max_length=100),
    level: Level | None = None,
    route: RouteType | None = None,
    active: Literal["all", "active", "inactive"] = "all",
    sort: Literal["featured", "name"] = "name",
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=40),
    _admin: CurrentAdmin = Depends(abroad_admin),
    db: SafeFirestore = Depends(get_db),
) -> dict[str, Any]:
    store.invalidate()  # admins always see the latest data
    rows = [row for row in store.all_universities(db)
            if active == "all" or row["active"] == (active == "active")]
    response.headers["Cache-Control"] = NO_STORE
    return _page(_filtered(rows, country, q, level, route, sort), limit, cursor, ADMIN_SUMMARY_KEYS)


@router.get("/admin/universities/{slug}", response_model=UniversityAdmin)
def admin_get_university(
    slug: str, response: Response,
    _admin: CurrentAdmin = Depends(abroad_admin), db: SafeFirestore = Depends(get_db),
) -> dict[str, Any]:
    data = _require_existing(db, _admin_slug(slug))
    response.headers["Cache-Control"] = NO_STORE
    return _pick(store.normalize(slug, data), ADMIN_KEYS)


@router.put("/admin/universities/{slug}", response_model=UniversityAdmin)
def admin_put_university(
    slug: str, body: UniversityWrite, response: Response,
    admin: CurrentAdmin = Depends(abroad_admin), db: SafeFirestore = Depends(get_db),
) -> dict[str, Any]:
    _admin_slug(slug)
    sent = set(body.model_fields_set)
    if not sent:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nothing to change.")
    for required in ("name", "country", "active"):
        if required in sent and getattr(body, required) is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{required} cannot be cleared.")
    existing = store.get_raw(db, slug)
    if existing is None and not (body.name and body.country):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A new university needs name and country.")
    changes = body.model_dump(include=sent, exclude_none=False)
    for key in ("campuses", "levels", "routes", "gallery", "dataSources"):
        if key in changes and changes[key] is None:
            changes[key] = []
    # Keep every stored field we do not know about (never drop data written by someone else).
    doc = {**(existing or {}), **changes, "slug": slug}
    doc.setdefault("seedSlug", slug)
    doc.setdefault("active", True)
    if existing is None:
        doc["createdAt"] = store.utcnow_iso()
    store.put_raw(db, slug, _stamp(doc, admin, sent))
    response.headers["Cache-Control"] = NO_STORE
    response.status_code = status.HTTP_201_CREATED if existing is None else status.HTTP_200_OK
    return _pick(store.normalize(slug, doc), ADMIN_KEYS)


@router.delete("/admin/universities/{slug}", response_model=DeleteOut)
def admin_delete_university(
    slug: str, response: Response,
    hard: bool = Query(default=False, description="remove the document and its images instead of hiding it"),
    admin: CurrentAdmin = Depends(abroad_admin), db: SafeFirestore = Depends(get_db),
) -> dict[str, Any]:
    existing = _require_existing(db, _admin_slug(slug))
    response.headers["Cache-Control"] = NO_STORE
    if hard:
        store.delete_raw(db, slug)
        try:
            media.delete_prefix(slug)
        except Exception:  # noqa: BLE001 - images are best effort; the document is already gone
            pass
        return {"slug": slug, "deleted": "hard"}
    # Soft delete: hidden from the website; "active" is marked admin-edited so a re-seed never revives it.
    store.put_raw(db, slug, _stamp({**existing, "active": False}, admin, {"active"}))
    return {"slug": slug, "deleted": "soft"}


@router.post("/admin/universities/{slug}/images", response_model=ImageUploadOut, status_code=status.HTTP_201_CREATED)
def admin_upload_image(
    slug: str,
    response: Response,
    file: UploadFile = File(..., description="JPEG, PNG or WebP, at most 3 MB"),
    kind: ImageKind = Form(...),
    source: ImageSource = Form("upload"),
    credit: str | None = Form(None),
    license: str | None = Form(None),  # noqa: A002 - public field name
    licenseUrl: str | None = Form(None),
    sourceUrl: str | None = Form(None),
    caption: str | None = Form(None),
    attach: bool = Form(False, description="also set it as cover/logo or append it to the gallery"),
    admin: CurrentAdmin = Depends(abroad_admin),
    db: SafeFirestore = Depends(get_db),
) -> dict[str, Any]:
    existing = _require_existing(db, _admin_slug(slug))
    if attach and kind == "gallery":
        gallery = existing.get("gallery") if isinstance(existing.get("gallery"), list) else []
        if len(gallery) >= GALLERY_MAX:
            raise HTTPException(status.HTTP_409_CONFLICT, f"The gallery already has {GALLERY_MAX} images.")

    data = file.file.read(media.MAX_BYTES + 1)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The file is empty.")
    if len(data) > media.MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Images must be at most 3 MB.")
    content_type = media.sniff(data[:16])
    if content_type is None:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Only JPEG, PNG or WebP images are accepted.")

    def build(url: str) -> Image:
        return Image(url=url, source=source, credit=credit or None, license=license or None,
                     licenseUrl=licenseUrl or None, sourceUrl=sourceUrl or None,
                     caption=(caption or None) if kind == "gallery" else None)

    try:  # check attribution before anything is stored
        build("https://storage.googleapis.com/placeholder/x")
    except ValidationError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, error.errors(include_url=False, include_context=False)) from error

    path = media.object_path(slug, media.TYPES[content_type])
    url = media.put_public(path, data, content_type)
    image = build(url).model_dump(exclude_none=True)

    if attach:
        doc = dict(existing)
        if kind == "gallery":
            gallery = [g for g in (doc.get("gallery") if isinstance(doc.get("gallery"), list) else [])]
            doc["gallery"] = [*gallery, image]
            field = "gallery"
        else:
            field = "coverImage" if kind == "cover" else "logo"
            doc[field] = image
        store.put_raw(db, slug, _stamp(doc, admin, {field}))

    response.headers["Cache-Control"] = NO_STORE
    return {"kind": kind, "url": url, "path": path, "contentType": content_type, "size": len(data),
            "attached": attach, "image": image}
