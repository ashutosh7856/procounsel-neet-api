"""Seed ``abroadUniversities`` from the website's list + the Wikidata/Commons manifest (collect_images.py).

    # dry run (default): no database or bucket access, prints a summary, optionally writes the planned docs
    .venv/bin/python -m scripts.abroad.seed_universities --manifest /tmp/abroad-manifest.json --out /tmp/plan.json
    # dry run that also reads the live docs (read-only) to show what would change / which fields admins own
    .venv/bin/python -m scripts.abroad.seed_universities --manifest /tmp/abroad-manifest.json --compare
    # real run: writes documents and re-hosts the chosen images in our bucket
    .venv/bin/python -m scripts.abroad.seed_universities --manifest /tmp/abroad-manifest.json --write

Rules:
  * Document id = slug (``scripts/abroad/seed_source.py``: a website slug used in two countries gets
    ``-{country}``; ``seedSlug`` keeps the website's slug). Re-running updates the same documents.
  * Fields listed in a document's ``adminEdited`` (set by the admin API) are never overwritten, and fields this
    script does not know are kept. Unchanged documents are not written at all.
  * Wikidata facts and images are used only for ``high`` matches (``--min-confidence medium`` to include
    medium ones). Commons-category gallery photos are skipped unless ``--category-gallery`` (they need review).
  * ``--write`` downloads each chosen image from Wikimedia (generic bot User-Agent), resizes it to ≤1600px WebP
    (+ a 640px card copy; logos ≤512px) and uploads it public-read to ``abroad/universities/{slug}/{uuid}.webp``
    in the Java bucket (``BUCKET_NAME``; needs Pillow). The uuid is derived from the Commons file, so a re-run
    overwrites the same objects instead of adding new ones; images whose ``sourceUrl`` is already stored are
    not downloaded again. Every image keeps its credit, license and Commons page for attribution.
  * Universities are never deleted by this script; admins hide them with DELETE (``active: false``).
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.abroad.seed_source import DEFAULT_SOURCE, load_seed

COLLECTION = "abroadUniversities"
USER_AGENT = "ProCounselBot/1.0 (+https://procounsel.co.in)"
CONFIDENCE_ORDER = {"high": 2, "medium": 1, "low": 0, "none": -1}
SEED_SOURCE_NAME = "ProCounsel study-abroad university list"
# Fields this script manages (everything else on a document is left alone).
SEEDED_FIELDS = (
    "name", "country", "campuses", "levels", "routes", "city", "description", "descriptionSource", "website",
    "founded", "coverImage", "gallery", "logo", "dataSources", "wikidataId", "seedSlug",
)
PHOTO_MAX, THUMB_MAX, LOGO_MAX = 1600, 640, 512
UUID_NS = uuid.UUID("6f1c2a52-6a3e-4d5e-9a57-0b7f4e1d2c10")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def image_from(candidate: dict[str, Any], caption: str | None = None) -> dict[str, Any]:
    """Manifest image candidate -> stored Image (still pointing at Wikimedia until --write re-hosts it)."""
    out = {
        "url": candidate.get("thumbUrl") or candidate["url"], "thumbUrl": None, "source": "wikimedia",
        "credit": candidate["credit"], "license": candidate["license"], "licenseUrl": candidate.get("licenseUrl"),
        "sourceUrl": candidate["sourceUrl"], "caption": caption,
        "width": candidate.get("width"), "height": candidate.get("height"),
    }
    if out["licenseUrl"] and not str(out["licenseUrl"]).startswith("https://"):
        out["licenseUrl"] = "https://" + str(out["licenseUrl"]).split("://", 1)[-1]
    return {k: v for k, v in out.items() if v is not None}


def caption_of(candidate: dict[str, Any]) -> str | None:
    name = str(candidate.get("file") or "").removeprefix("File:").rsplit(".", 1)[0].replace("_", " ").strip()
    return name[:200] or None


def build_doc(uni: dict[str, Any], entry: dict[str, Any] | None, args: argparse.Namespace) -> dict[str, Any]:
    retrieved = now_iso()[:10]
    doc: dict[str, Any] = {
        "slug": uni["slug"], "seedSlug": uni["seedSlug"], "name": uni["name"], "country": uni["country"],
        "campuses": uni.get("campuses") or [], "levels": uni.get("levels") or [], "routes": uni.get("routes") or [],
        "city": None, "description": None, "descriptionSource": None, "website": None, "founded": None,
        "coverImage": None, "gallery": [], "logo": None, "wikidataId": None,
        "dataSources": [{"kind": "seed", "name": SEED_SOURCE_NAME, "url": None, "license": None,
                         "retrievedAt": retrieved}],
    }
    if not entry:
        return doc
    match = entry.get("match") or {}
    if CONFIDENCE_ORDER.get(match.get("confidence", "none"), -1) < CONFIDENCE_ORDER[args.min_confidence]:
        return doc
    fields = entry.get("fields") or {}
    images = entry.get("images") or {}
    doc.update({
        "wikidataId": match.get("qid"), "city": fields.get("city"), "website": fields.get("website"),
        "founded": fields.get("founded"), "description": fields.get("description"),
        "descriptionSource": fields.get("descriptionSource"),
    })
    doc["dataSources"].append({"kind": "wikidata", "name": "Wikidata", "url": match.get("url"), "license": "CC0",
                               "retrievedAt": retrieved})
    if fields.get("descriptionSource"):
        doc["dataSources"].append({"kind": "wikipedia", "name": "Wikipedia", "url": fields["descriptionSource"]["url"],
                                   "license": "CC BY-SA 4.0", "retrievedAt": retrieved})
    if images.get("cover"):
        doc["coverImage"] = image_from(images["cover"])
    if images.get("logo"):
        doc["logo"] = image_from(images["logo"])
    gallery = [g for g in images.get("gallery") or [] if args.category_gallery or not g.get("needsReview")]
    doc["gallery"] = [image_from(g, caption_of(g)) for g in gallery[: args.gallery]]
    if doc["coverImage"] or doc["gallery"] or doc["logo"]:
        doc["dataSources"].append({"kind": "wikimedia-commons", "name": "Wikimedia Commons",
                                   "url": "https://commons.wikimedia.org/", "license": "per image",
                                   "retrievedAt": retrieved})
    return doc


def merge(existing: dict[str, Any] | None, planned: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Existing doc + planned seed fields, skipping admin-edited ones. Returns (doc, changed field names)."""
    current = dict(existing or {})
    locked = {f for f in current.get("adminEdited") or [] if isinstance(f, str)}
    changed = []
    for field in SEEDED_FIELDS:
        if field in locked:
            continue
        new = planned.get(field)
        old = current.get(field)
        if field in ("coverImage", "logo") and _same_image(old, new):
            continue  # already re-hosted from the same Commons file
        if field == "gallery" and isinstance(old, list) and isinstance(new, list) and len(old) == len(new) and all(
                _same_image(a, b) for a, b in zip(old, new)):
            continue
        if field == "dataSources" and _same_sources(old, new):
            continue
        if old != new:
            current[field] = new
            changed.append(field)
    current["slug"] = planned["slug"]
    if existing is None:
        current.setdefault("active", True)
        current["adminEdited"] = []
        current["createdAt"] = now_iso()
        changed.append("(new)")
    return current, changed


def _same_image(old: Any, new: Any) -> bool:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return old == new
    keys = ("sourceUrl", "credit", "license", "caption")
    return all(old.get(k) == new.get(k) for k in keys) and bool(old.get("sourceUrl"))


def _same_sources(old: Any, new: Any) -> bool:
    strip = lambda rows: [{k: v for k, v in r.items() if k != "retrievedAt"} for r in rows or [] if isinstance(r, dict)]  # noqa: E731
    return isinstance(old, list) and strip(old) == strip(new)


# ---------------------------------------------------------------- image re-hosting (--write only)
class Rehoster:
    def __init__(self) -> None:
        import httpx

        try:
            from PIL import Image as _  # noqa: F401
        except ImportError as error:  # pragma: no cover - local tool
            raise SystemExit("--write needs Pillow: uv pip install --python .venv/bin/python pillow") from error
        from api.abroad import media

        if not media.enabled():
            raise SystemExit("--write needs BUCKET_NAME (or ABROAD_MEDIA_BUCKET) and Firebase credentials.")
        self.media = media
        self.http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True)
        self.uploaded = 0

    def _download(self, url: str) -> bytes:
        delay = 2.0
        for _ in range(6):
            response = self.http.get(url)
            if response.status_code == 200:
                time.sleep(0.3)
                return response.content
            if response.status_code in (429, 500, 502, 503, 504):
                time.sleep(float(response.headers.get("Retry-After") or delay))
                delay = min(delay * 2, 60)
                continue
            response.raise_for_status()
        raise RuntimeError(f"could not download {url}")

    def _webp(self, data: bytes, max_side: int, keep_alpha: bool) -> bytes:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGBA" if keep_alpha else "RGB")
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, "WEBP", quality=82, method=6)
            return out.getvalue()

    def _put(self, slug: str, key: str, data: bytes) -> str:
        name = uuid.uuid5(UUID_NS, key).hex
        path = f"{self.media.PREFIX}/{slug}/{name}.webp"
        self.uploaded += 1
        return self.media.put_public(path, data, "image/webp")

    def put_logo_bytes(self, slug: str, key: str, raw: bytes) -> tuple[str, int, int]:
        """Re-host an already downloaded logo (e.g. from the official website): (url, width, height)."""
        from PIL import Image

        data = self._webp(raw, LOGO_MAX, True)
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
        return self._put(slug, key + "#logo", data), width, height

    def rehost(self, slug: str, image: dict[str, Any], kind: str) -> dict[str, Any]:
        raw = self._download(image["url"])
        if kind == "logo":
            return {**image, "url": self._put(slug, image["sourceUrl"] + "#logo", self._webp(raw, LOGO_MAX, True))}
        big = self._webp(raw, PHOTO_MAX, False)
        thumb = self._webp(raw, THUMB_MAX, False)
        from PIL import Image

        with Image.open(io.BytesIO(big)) as img:
            width, height = img.size
        return {**image, "url": self._put(slug, image["sourceUrl"] + "#photo", big),
                "thumbUrl": self._put(slug, image["sourceUrl"] + "#thumb", thumb), "width": width, "height": height}


def rehost_doc(doc: dict[str, Any], changed: list[str], hoster: Rehoster) -> None:
    """Replace Wikimedia URLs with our bucket copies for image fields this run changes."""
    slug = doc["slug"]
    for field, kind in (("coverImage", "cover"), ("logo", "logo")):
        image = doc.get(field)
        if field in changed and isinstance(image, dict) and image.get("source") == "wikimedia" \
                and "storage.googleapis.com" not in image["url"]:
            doc[field] = hoster.rehost(slug, image, kind)
    if "gallery" in changed and isinstance(doc.get("gallery"), list):
        doc["gallery"] = [
            hoster.rehost(slug, g, "gallery") if g.get("source") == "wikimedia" and "storage.googleapis.com" not in g["url"]
            else g for g in doc["gallery"]
        ]


# ---------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description="Seed abroadUniversities (dry run unless --write).")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="Website abroadUniversities.ts")
    parser.add_argument("--manifest", type=Path, help="collect_images.py output (omit = website fields only)")
    parser.add_argument("--min-confidence", choices=("high", "medium"), default="high")
    parser.add_argument("--gallery", type=int, default=4, help="max gallery images per university (≤8)")
    parser.add_argument("--category-gallery", action="store_true",
                        help="also use Commons-category photos (flagged needsReview in the manifest)")
    parser.add_argument("--only", help="comma-separated slugs")
    parser.add_argument("--out", type=Path, help="dry run: write the planned documents here (JSON)")
    parser.add_argument("--compare", action="store_true", help="dry run: read live docs (read-only) to diff")
    parser.add_argument("--write", action="store_true", help="write to Firestore and the bucket (REAL DATA)")
    args = parser.parse_args()
    args.gallery = max(0, min(args.gallery, 8))

    seed = load_seed(args.source)
    if args.only:
        wanted = set(args.only.split(","))
        seed = [u for u in seed if u["slug"] in wanted]
    entries: dict[str, Any] = {}
    if args.manifest:
        entries = json.loads(args.manifest.read_text(encoding="utf-8")).get("universities", {})
    planned = [build_doc(uni, entries.get(uni["slug"]), args) for uni in seed]

    summary = {
        "documents": len(planned),
        "withWikidata": sum(1 for d in planned if d["wikidataId"]),
        "cover": sum(1 for d in planned if d["coverImage"]),
        "logo": sum(1 for d in planned if d["logo"]),
        "gallery": sum(1 for d in planned if d["gallery"]),
        "galleryImages": sum(len(d["gallery"]) for d in planned),
        "description": sum(1 for d in planned if d["description"]),
        "website": sum(1 for d in planned if d["website"]),
        "city": sum(1 for d in planned if d["city"]),
        "byCountry": {c: sum(1 for d in planned if d["country"] == c) for c in ("usa", "uk", "australia", "ireland")},
        "imagesToRehost": sum((1 if d["coverImage"] else 0) * 2 + (1 if d["logo"] else 0) + 2 * len(d["gallery"])
                              for d in planned),
    }
    print(json.dumps({"mode": "write" if args.write else "dry-run", "minConfidence": args.min_confidence,
                      **summary}, indent=1))
    if args.out:
        args.out.write_text(json.dumps(planned, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"planned documents written to {args.out}", file=sys.stderr)

    if not args.write and not args.compare:
        print("dry run: nothing read from or written to the database.", file=sys.stderr)
        return 0

    from api.db import get_db
    from api.db.firebase import DB_TIMEOUT

    db = get_db()
    existing = {snap.id: snap.to_dict() or {} for snap in db.collection(COLLECTION).stream(timeout=DB_TIMEOUT)}
    plans = []
    for doc in planned:
        merged, changed = merge(existing.get(doc["slug"]), doc)
        plans.append((merged, changed))
    stats = {"new": sum(1 for _, c in plans if "(new)" in c),
             "changed": sum(1 for _, c in plans if c and "(new)" not in c),
             "unchanged": sum(1 for _, c in plans if not c),
             "adminLocked": sum(1 for d, _ in plans if d.get("adminEdited")),
             "notInSeed": sorted(set(existing) - {d["slug"] for d in planned})}
    print(json.dumps(stats, indent=1))
    if not args.write:
        for doc, changed in plans[:20]:
            if changed:
                print(f"  {doc['slug']}: {', '.join(changed)}")
        print("compare only: nothing written.", file=sys.stderr)
        return 0

    hoster = Rehoster()
    written = 0
    batch = db.batch()
    pending = 0
    for doc, changed in plans:
        if not changed:
            continue
        try:
            rehost_doc(doc, changed, hoster)
        except Exception as error:  # noqa: BLE001 - one bad image must not stop the seed
            print(f"  {doc['slug']}: image re-host failed ({error}); keeping the document without new images",
                  file=sys.stderr)
            for field in ("coverImage", "logo"):
                if field in changed and isinstance(doc.get(field), dict) and "storage.googleapis.com" not in doc[field]["url"]:
                    doc[field] = (existing.get(doc["slug"]) or {}).get(field)
            if "gallery" in changed:
                doc["gallery"] = [g for g in doc.get("gallery") or [] if "storage.googleapis.com" in g.get("url", "")]
        doc["updatedAt"] = now_iso()
        doc["updatedBy"] = "seed"
        batch.set(db.collection(COLLECTION).document(doc["slug"]), doc)
        pending += 1
        written += 1
        if pending >= 200:
            batch.commit(timeout=DB_TIMEOUT * 3)
            batch, pending = db.batch(), 0
    if pending:
        batch.commit(timeout=DB_TIMEOUT * 3)
    print(f"wrote {written} documents, uploaded {hoster.uploaded} image objects.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
