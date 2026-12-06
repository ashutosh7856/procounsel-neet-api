"""scripts/partner_photos/upload_partner_photos.py against a fake Java admin API (no network, no database)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

from scripts.partner_photos import upload_partner_photos as up  # noqa: E402

BASE = "https://java.test"


def _photo(path: Path, size: tuple[int, int], mode: str = "RGB") -> str:
    Image.new(mode, size, (30, 120, 200) if mode == "RGB" else (30, 120, 200, 128)).save(path)
    return path.name


def _manifest(tmp_path: Path, photos: list[dict], slug: str = "iims-pune", extra: list | None = None) -> Path:
    colleges = [{"id": slug, "set": "partner", "name": "IIMS", "photos": photos}] + (extra or [])
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"colleges": colleges}))
    return path


class FakeJava:
    def __init__(self, partners: list[dict]) -> None:
        self.partners = {p["slug"]: p for p in partners}
        self.uploads: list[tuple[str, str, bytes, str]] = []
        self.saves: list[tuple[str, dict]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer tok"
        path = request.url.path
        if request.method == "GET" and path == "/api/partnerColleges/all":
            return httpx.Response(200, json=list(self.partners.values()))
        if request.method == "POST" and path.endswith("/photos"):
            slug = path.split("/")[3]
            body = request.read()
            ctype = request.headers["content-type"]
            assert ctype.startswith("multipart/form-data")
            kind = next(k for k in ("cover", "logo", "gallery") if f'name="kind"\r\n\r\n{k}'.encode() in body)
            assert f'name="photo"; filename="{kind}.webp"'.encode() in body
            assert b"Content-Type: image/webp" in body
            start = body.index(b"RIFF")
            self.uploads.append((slug, kind, body[start:], ctype))
            return httpx.Response(200, json={"url": f"https://storage.googleapis.com/b/partnerColleges/{slug}/{kind}_{len(self.uploads)}.webp"})
        if request.method == "PUT":
            slug = path.rsplit("/", 1)[1]
            body = json.loads(request.read())
            self.saves.append((slug, body))
            return httpx.Response(200, json={"slug": slug, **body})
        return httpx.Response(404, json={"message": "nope"})


def _api(fake: FakeJava) -> up.JavaAdminApi:
    return up.JavaAdminApi(BASE, "tok", client=httpx.Client(transport=httpx.MockTransport(fake.handler)))


PARTNER = {
    "slug": "iims-pune", "collegeName": "IIMS Pune", "active": False,
    "applyLinks": [{"label": "Apply", "url": "https://x.example/apply?utm_source=pc"}],
    "coverUrl": None, "logoUrl": None, "gallery": [], "updatedAt": 1, "updatedBy": "9999999999",
}


def test_shrink_matches_admin_limits(tmp_path):
    big = tmp_path / "big.jpg"
    _photo(big, (4000, 2000))
    data = up.shrink_photo(big, "cover")
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    with Image.open(__import__("io").BytesIO(data)) as im:
        assert im.size == (1600, 800)
    logo = tmp_path / "logo.png"
    _photo(logo, (1000, 500), "RGBA")
    with Image.open(__import__("io").BytesIO(up.shrink_photo(logo, "logo"))) as im:
        assert im.size == (400, 200) and im.mode == "RGBA"
    small = tmp_path / "small.jpg"
    _photo(small, (900, 600))
    with Image.open(__import__("io").BytesIO(up.shrink_photo(small, "gallery"))) as im:
        assert im.size == (900, 600)  # never enlarged


def test_dry_run_uploads_nothing(tmp_path):
    photos = [{"file": _photo(tmp_path / "c.jpg", (2000, 1000)), "role": "cover"}]
    fake = FakeJava([PARTNER])
    failures = up.run(_manifest(tmp_path, photos), _api(fake), write=False, replace=False, only=set(), log=lambda *_: None)
    assert failures == 0 and fake.uploads == [] and fake.saves == []


def test_write_uploads_and_keeps_other_fields(tmp_path):
    photos = [
        {"file": _photo(tmp_path / "c.jpg", (2000, 1000)), "role": "cover"},
        {"file": _photo(tmp_path / "g1.jpg", (1200, 800)), "role": "gallery", "caption": " Library "},
        {"file": _photo(tmp_path / "g2.jpg", (1200, 800)), "role": "gallery"},
        {"file": _photo(tmp_path / "x.jpg", (1200, 800)), "role": "extra"},
        {"file": _photo(tmp_path / "l.png", (300, 300), "RGBA"), "role": "logo"},
    ]
    featured = {"id": "CEP_PUNE", "set": "featured", "photos": [{"file": "c.jpg", "role": "cover"}]}
    fake = FakeJava([PARTNER])
    failures = up.run(_manifest(tmp_path, photos, extra=[featured]), _api(fake), write=True, replace=False, only=set(), log=lambda *_: None)
    assert failures == 0
    assert [(s, k) for s, k, _, _ in fake.uploads] == [("iims-pune", "cover"), ("iims-pune", "logo"), ("iims-pune", "gallery"), ("iims-pune", "gallery")]
    assert len(fake.saves) == 1
    slug, body = fake.saves[0]
    assert slug == "iims-pune"
    assert set(body) == {"collegeName", "active", "applyLinks", "coverUrl", "logoUrl", "gallery"}
    assert body["active"] is False and body["applyLinks"] == PARTNER["applyLinks"] and body["collegeName"] == "IIMS Pune"
    assert body["coverUrl"].endswith("cover_1.webp") and body["logoUrl"].endswith("logo_2.webp")
    assert body["gallery"] == [
        {"url": "https://storage.googleapis.com/b/partnerColleges/iims-pune/gallery_3.webp", "caption": "Library"},
        {"url": "https://storage.googleapis.com/b/partnerColleges/iims-pune/gallery_4.webp", "caption": None},
    ]


def test_existing_photos_skipped_unless_replace(tmp_path):
    photos = [
        {"file": _photo(tmp_path / "c.jpg", (2000, 1000)), "role": "cover"},
        {"file": _photo(tmp_path / "g.jpg", (1200, 800)), "role": "gallery"},
    ]
    has = {**PARTNER, "coverUrl": "https://storage.googleapis.com/b/partnerColleges/iims-pune/old.webp",
           "gallery": [{"url": "https://storage.googleapis.com/b/partnerColleges/iims-pune/g.webp", "caption": None}]}
    fake = FakeJava([has])
    up.run(_manifest(tmp_path, photos), _api(fake), write=True, replace=False, only=set(), log=lambda *_: None)
    assert fake.uploads == [] and fake.saves == []
    up.run(_manifest(tmp_path, photos), _api(fake), write=True, replace=True, only=set(), log=lambda *_: None)
    assert [k for _, k, _, _ in fake.uploads] == ["cover", "gallery"]
    body = fake.saves[0][1]
    assert body["coverUrl"].endswith("cover_1.webp") and len(body["gallery"]) == 1


def test_unknown_partner_and_only_filter(tmp_path):
    photos = [{"file": _photo(tmp_path / "c.jpg", (2000, 1000)), "role": "cover"}]
    fake = FakeJava([])
    lines: list[str] = []
    up.run(_manifest(tmp_path, photos), _api(fake), write=True, replace=False, only=set(), log=lines.append)
    assert fake.uploads == [] and any("not a partner" in line for line in lines)
    fake = FakeJava([PARTNER])
    up.run(_manifest(tmp_path, photos), _api(fake), write=True, replace=False, only={"pibm-pune"}, log=lambda *_: None)
    assert fake.uploads == []


def test_forbidden_token_is_reported(tmp_path):
    api = up.JavaAdminApi(BASE, "tok", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(403, json={"message": "Only a super admin can change partner colleges"}))))
    with pytest.raises(RuntimeError, match="super admin"):
        api.list_all()


def test_write_requires_token(monkeypatch, tmp_path):
    monkeypatch.delenv("ADMIN_JWT", raising=False)
    with pytest.raises(SystemExit, match="ADMIN_JWT"):
        up.main([str(_manifest(tmp_path, [])), "--write"])
