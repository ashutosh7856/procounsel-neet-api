"""Upload reviewed partner-college photos through the Java admin API, exactly as the Admin panel does.

    ADMIN_JWT=<token> .venv/bin/python -m scripts.partner_photos.upload_partner_photos MANIFEST            # dry run
    ADMIN_JWT=<token> .venv/bin/python -m scripts.partner_photos.upload_partner_photos MANIFEST --write    # upload
    ... --only iims-pune,pibm-pune      only these partner slugs
    ... --replace                       also replace a cover / logo / gallery that is already set

Same calls as Admin (Admin/src/lib/partnerCollegesApi.ts, "MBA > Partner colleges"):
  GET  {backend}/api/partnerColleges/all                 current partners (admin token)
  POST {backend}/api/partnerColleges/{slug}/photos       multipart: ``photo`` (file) + ``kind`` (cover|logo|gallery)
                                                         -> {"url": "https://storage.googleapis.com/.../partnerColleges/..."}
  PUT  {backend}/api/partnerColleges/{slug}              JSON {collegeName, active, applyLinks, coverUrl, logoUrl, gallery}
Every call sends ``Authorization: Bearer $ADMIN_JWT``; the Java backend only lets super admins upload or save.
Photos are shrunk first like Admin's ``shrinkPhoto``: longest side 1600 px (logos 400 px), WebP at quality 82
(the backend refuses anything that is not JPEG/PNG/WebP or is over 3 MB).

The PUT overwrites the whole partner document, so the body is the partner as GET /all returned it, with only the
photo fields changed - apply links, name and the shown/hidden switch are sent back unchanged. A college that is not
yet a partner (not in GET /all) is skipped: add it in Admin first. Fields that already have photos are skipped
unless ``--replace``; with ``--replace`` the gallery is replaced as a whole.

Manifest (made by the photo collector, then reviewed by a person)::

    {"colleges": [{"id": "<partner slug>", "set": "partner", "name": "...",
                   "photos": [{"file": "images/<slug>/photo_00.jpg", "role": "cover|gallery|logo|extra|skip",
                               "caption": null, "sourcePage": "...", "imageUrl": "...", "width": 1920, "height": 1080}]}]}

Only roles cover, logo and gallery are uploaded (first cover, first logo, up to 8 gallery photos in order);
``file`` is relative to the manifest's folder. Colleges whose ``set`` is not ``partner`` are ignored.
Nothing here touches Firestore or the bucket directly; this script needs Pillow and httpx.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_BACKEND = "https://procounsellor-backend-1000407154647.asia-south1.run.app"
KINDS = ("cover", "logo", "gallery")
MAX_GALLERY = 8
MAX_CAPTION = 120
MAX_PHOTO_BYTES = 3 * 1024 * 1024
WEBP_QUALITY = 82  # Admin: canvas.toBlob(..., 'image/webp', 0.82)


def max_side(kind: str) -> int:
    return 400 if kind == "logo" else 1600


def shrink_photo(path: Path, kind: str) -> bytes:
    """Admin's shrinkPhoto in Pillow: honour EXIF rotation, fit the longest side, re-encode as WebP."""
    try:
        from PIL import Image, ImageOps
    except ImportError as error:  # pragma: no cover - depends on the venv
        raise SystemExit("This script needs Pillow: uv pip install --python .venv/bin/python pillow") from error
    with Image.open(path) as source:
        if (source.format or "").upper() not in ("JPEG", "PNG", "WEBP", "MPO"):
            raise ValueError(f"{path.name}: use a JPEG, PNG or WebP photo (got {source.format})")
        image = ImageOps.exif_transpose(source)
        limit = max_side(kind)
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
        if kind != "logo" and image.mode == "RGBA":
            image = image.convert("RGB")
        image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        image.save(out, "WEBP", quality=WEBP_QUALITY, method=4)
        image.close()
    data = out.getvalue()
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError(f"{path.name}: still larger than 3 MB after shrinking")
    return data


@dataclass
class Plan:
    slug: str
    name: str
    cover: Path | None = None
    logo: Path | None = None
    gallery: list[tuple[Path, str | None]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def files(self) -> list[tuple[str, Path]]:
        out: list[tuple[str, Path]] = []
        if self.cover:
            out.append(("cover", self.cover))
        if self.logo:
            out.append(("logo", self.logo))
        out.extend(("gallery", p) for p, _ in self.gallery)
        return out


def load_manifest(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    colleges = data.get("colleges") if isinstance(data, dict) else None
    if not isinstance(colleges, list):
        raise SystemExit(f"{path}: expected {{\"colleges\": [...]}}")
    return colleges


def wanted(college: dict[str, Any], base: Path) -> Plan:
    """The photos a reviewed manifest entry asks for (roles cover/logo/gallery), files checked to exist."""
    plan = Plan(slug=str(college.get("id") or ""), name=str(college.get("name") or college.get("id") or ""))
    for photo in college.get("photos") or []:
        if not isinstance(photo, dict):
            continue
        role = photo.get("role")
        if role not in KINDS:
            continue
        file = base / str(photo.get("file") or "")
        if not photo.get("file") or not file.is_file():
            plan.skipped.append(f"{role}: file missing ({photo.get('file')})")
            continue
        caption = photo.get("caption")
        caption = caption.strip()[:MAX_CAPTION] or None if isinstance(caption, str) else None
        if role == "cover" and plan.cover is None:
            plan.cover = file
        elif role == "logo" and plan.logo is None:
            plan.logo = file
        elif role == "gallery" and len(plan.gallery) < MAX_GALLERY:
            plan.gallery.append((file, caption))
        else:
            plan.skipped.append(f"{role}: extra {role} photo ignored ({photo.get('file')})")
    return plan


def apply_existing(plan: Plan, current: dict[str, Any] | None, replace: bool) -> Plan:
    """Drop the fields that already have photos (unless replace)."""
    if current is None or replace:
        return plan
    if plan.cover and current.get("coverUrl"):
        plan.skipped.append("cover: already set (use --replace)")
        plan.cover = None
    if plan.logo and current.get("logoUrl"):
        plan.skipped.append("logo: already set (use --replace)")
        plan.logo = None
    if plan.gallery and current.get("gallery"):
        plan.skipped.append(f"gallery: already has {len(current['gallery'])} photo(s) (use --replace)")
        plan.gallery = []
    return plan


def to_input(partner: dict[str, Any]) -> dict[str, Any]:
    """Admin's toInput(): the fields PUT expects, as GET /all returned them."""
    return {
        "collegeName": partner.get("collegeName"),
        "active": partner.get("active") if isinstance(partner.get("active"), bool) else True,
        "applyLinks": partner.get("applyLinks") or [],
        "coverUrl": partner.get("coverUrl") or None,
        "logoUrl": partner.get("logoUrl") or None,
        "gallery": partner.get("gallery") or [],
    }


class JavaAdminApi:
    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None) -> None:
        self.base = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=httpx.Timeout(60, connect=15))
        self.headers = {"Authorization": f"Bearer {token}"}

    @staticmethod
    def _check(response: httpx.Response, what: str) -> None:
        if response.is_success:
            return
        try:
            body = response.json()
        except ValueError:
            body = response.text[:300]
        message = body
        if isinstance(body, dict):
            message = " ".join(body.get("errors") or []) or body.get("message") or body
        if response.status_code in (401, 403):
            message = f"{message} - is ADMIN_JWT a fresh super-admin token?"
        raise RuntimeError(f"{what}: HTTP {response.status_code}: {message}")

    def list_all(self) -> list[dict[str, Any]]:
        response = self.client.get(f"{self.base}/api/partnerColleges/all", headers=self.headers)
        self._check(response, "GET /api/partnerColleges/all")
        data = response.json()
        return data if isinstance(data, list) else []

    def upload(self, slug: str, kind: str, data: bytes) -> str:
        response = self.client.post(
            f"{self.base}/api/partnerColleges/{quote(slug, safe='')}/photos",
            headers=self.headers,
            data={"kind": kind},
            files={"photo": (f"{kind}.webp", data, "image/webp")},
        )
        self._check(response, f"upload {kind} for {slug}")
        url = response.json().get("url")
        if not isinstance(url, str) or not url.startswith("https://storage.googleapis.com/"):
            raise RuntimeError(f"upload {kind} for {slug}: unexpected response {response.text[:200]}")
        return url

    def save(self, slug: str, body: dict[str, Any]) -> dict[str, Any]:
        response = self.client.put(f"{self.base}/api/partnerColleges/{quote(slug, safe='')}", headers=self.headers, json=body)
        self._check(response, f"save {slug}")
        return response.json()


def run(manifest: Path, api: JavaAdminApi | None, *, write: bool, replace: bool, only: set[str], log=print) -> int:
    """Plan (and with write=True, upload + save) every partner college in the manifest. Returns failures."""
    base = manifest.parent
    current: dict[str, dict[str, Any]] | None = None
    if api is not None:
        current = {str(p.get("slug")): p for p in api.list_all() if isinstance(p, dict) and p.get("slug")}
        log(f"{len(current)} partner college(s) on the backend")
    failures = 0
    for college in load_manifest(manifest):
        slug = str(college.get("id") or "")
        if college.get("set", "partner") != "partner" or (only and slug not in only):
            continue
        plan = wanted(college, base)
        partner = None if current is None else current.get(slug)
        if current is not None and partner is None:
            log(f"- {slug}: not a partner on the backend yet; add it in Admin > MBA > Partner colleges first. Skipped.")
            continue
        plan = apply_existing(plan, partner, replace)
        files = plan.files()
        log(f"- {slug}: cover {'yes' if plan.cover else 'no'}, logo {'yes' if plan.logo else 'no'}, gallery {len(plan.gallery)}")
        for note in plan.skipped:
            log(f"    skipped {note}")
        if not files:
            continue
        shrunk: list[tuple[str, Path, bytes]] = []
        for kind, path in files:
            try:
                data = shrink_photo(path, kind)
            except Exception as error:  # noqa: BLE001 - report and carry on with the next photo
                failures += 1
                log(f"    ! {kind} {path.name}: {error}")
                continue
            log(f"    {kind:<7} {path.name} -> {len(data) // 1024} KB webp (max {max_side(kind)} px)")
            if write:
                shrunk.append((kind, path, data))
        if not write or api is None or partner is None:
            continue
        body = to_input(partner)
        new_gallery: list[dict[str, Any]] = []
        captions = {p: c for p, c in plan.gallery}
        uploaded = 0
        for kind, path, data in shrunk:
            try:
                url = api.upload(slug, kind, data)
            except Exception as error:  # noqa: BLE001
                failures += 1
                log(f"    ! upload {kind} {path.name}: {error}")
                continue
            uploaded += 1
            if kind == "cover":
                body["coverUrl"] = url
            elif kind == "logo":
                body["logoUrl"] = url
            else:
                new_gallery.append({"url": url, "caption": captions.get(path)})
        if new_gallery:
            body["gallery"] = new_gallery[:MAX_GALLERY]
        if not uploaded:
            continue
        try:
            api.save(slug, body)
            log(f"    saved {slug}: {uploaded} photo(s)")
        except Exception as error:  # noqa: BLE001
            failures += 1
            log(f"    ! {error}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("manifest", type=Path, help="reviewed manifest.json (files are relative to its folder)")
    parser.add_argument("--write", action="store_true", help="really upload and save (default: dry run)")
    parser.add_argument("--replace", action="store_true", help="also replace photos that are already set")
    parser.add_argument("--only", default="", help="comma-separated partner slugs")
    parser.add_argument("--backend", default=os.environ.get("JAVA_BACKEND_URL", DEFAULT_BACKEND))
    args = parser.parse_args(argv)
    token = os.environ.get("ADMIN_JWT", "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if args.write and not token:
        raise SystemExit("--write needs ADMIN_JWT (a super admin's token from an Admin login)")
    api = JavaAdminApi(args.backend, token) if token else None
    print(("WRITE" if args.write else "DRY RUN") + f" against {args.backend}")
    if api is None:
        print("No ADMIN_JWT: planning from the manifest only (cannot see which partners exist or have photos).")
    failures = run(args.manifest, api, write=args.write, replace=args.replace, only=set(filter(None, args.only.split(","))))
    if not args.write:
        print("Dry run: nothing was uploaded. Add --write to upload.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
