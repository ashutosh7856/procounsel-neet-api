"""Study-abroad universities API (api/abroad): public reads, admin edits and image upload, all in memory."""

from __future__ import annotations

import pytest

from api.abroad import media, store
from api.auth import CurrentAdmin, require_admin
from api.main import app

COL = "abroadUniversities"
SUPER = CurrentAdmin(admin_id="boss@pc.in", email="boss@pc.in", role="superAdmin")
COUNSELLOR = CurrentAdmin(admin_id="c@pc.in", email="c@pc.in", role="counsellor")
WIKI_IMG = {
    "url": "https://upload.wikimedia.org/a.jpg", "source": "wikimedia", "credit": "Jane Doe",
    "license": "CC BY-SA 4.0", "sourceUrl": "https://commons.wikimedia.org/wiki/File:A.jpg",
}
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


def uni(name: str, country: str = "uk", **extra):
    return {"name": name, "country": country, "seedSlug": extra.pop("seedSlug", None) or name.lower().replace(" ", "-"),
            "active": True, "levels": ["Postgraduate"], "routes": [{"type": "direct"}], **extra}


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setenv("ABROAD_CACHE_SECONDS", "0")
    monkeypatch.delenv("ABROAD_ADMIN_ROLES", raising=False)
    monkeypatch.setattr(store, "_last_good", None)
    store.invalidate()
    yield
    store.invalidate()


@pytest.fixture
def seeded(db):
    db.data[COL] = {
        "kent": uni("University of Kent", ranking={"source": "QS", "rank": 400, "year": 2026}, city="Canterbury"),
        "oxford": uni("University of Oxford", ranking={"source": "QS", "rank": 3, "year": 2026}, coverImage=WIKI_IMG),
        "bond": uni("Bond University", "australia", levels=["Undergraduate"], routes=[{"type": "pathway"}]),
        "hidden": uni("Hidden College", active=False),
        "elsewhere": uni("Elsewhere University", "canada"),
        "lcb-uk": uni("Le Cordon Bleu London", seedSlug="le-cordon-bleu"),
        "lcb-au": uni("Le Cordon Bleu Sydney", "australia", seedSlug="le-cordon-bleu"),
        "keep": {**uni("Keep Me"), "legacyField": "from someone else"},
    }
    return db


def as_admin(admin: CurrentAdmin):
    app.dependency_overrides[require_admin] = lambda: admin


# ---------------------------------------------------------------- public
def test_public_list_hides_inactive_and_unknown_countries_and_sorts_by_rank(api, seeded):
    res = api.get("/api/v1/abroad/universities", params={"limit": 100})
    assert res.status_code == 200
    assert "s-maxage" in res.headers["cache-control"]
    slugs = [u["slug"] for u in res.json()["items"]]
    assert "hidden" not in slugs and "elsewhere" not in slugs
    assert slugs[:2] == ["oxford", "kent"]  # ranked first, best rank first
    assert res.json()["total"] == 6


def test_public_list_filters_and_pages(api, seeded):
    assert [u["slug"] for u in api.get("/api/v1/abroad/universities", params={"country": "australia"}).json()["items"]] \
        == ["bond", "lcb-au"]
    assert [u["slug"] for u in api.get("/api/v1/abroad/universities", params={"q": "canterbury"}).json()["items"]] == ["kent"]
    assert [u["slug"] for u in api.get("/api/v1/abroad/universities", params={"route": "pathway"}).json()["items"]] == ["bond"]
    first = api.get("/api/v1/abroad/universities", params={"limit": 4}).json()
    assert len(first["items"]) == 4 and first["nextCursor"]
    rest = api.get("/api/v1/abroad/universities", params={"limit": 4, "cursor": first["nextCursor"]}).json()
    assert len(rest["items"]) == 2 and rest["nextCursor"] is None
    assert {u["slug"] for u in first["items"]}.isdisjoint(u["slug"] for u in rest["items"])
    assert api.get("/api/v1/abroad/universities", params={"cursor": "nonsense"}).status_code == 400


def test_countries_count_only_public_rows(api, seeded):
    body = api.get("/api/v1/abroad/countries").json()
    counts = {c["id"]: c["count"] for c in body["countries"]}
    assert counts == {"usa": 0, "uk": 4, "australia": 2, "ireland": 0} and body["total"] == 6


def test_detail_by_slug_or_website_slug(api, seeded):
    res = api.get("/api/v1/abroad/universities/oxford")
    assert res.status_code == 200 and res.json()["coverImage"]["credit"] == "Jane Doe"
    assert "active" not in res.json() and "adminEdited" not in res.json()  # admin-only keys stay private
    assert api.get("/api/v1/abroad/universities/le-cordon-bleu").status_code == 409
    one = api.get("/api/v1/abroad/universities/le-cordon-bleu", params={"country": "australia"})
    assert one.status_code == 200 and one.json()["slug"] == "lcb-au"
    assert api.get("/api/v1/abroad/universities/hidden").status_code == 404
    assert api.get("/api/v1/abroad/universities/Bad_Slug").status_code == 404


# ---------------------------------------------------------------- admin access
def test_admin_needs_allowed_role(api, seeded, monkeypatch):
    as_admin(COUNSELLOR)
    assert api.get("/api/v1/abroad/admin/universities").status_code == 403
    monkeypatch.setenv("ABROAD_ADMIN_ROLES", "counsellor")
    assert api.get("/api/v1/abroad/admin/universities").status_code == 200
    as_admin(SUPER)
    res = api.get("/api/v1/abroad/admin/universities", params={"active": "inactive"})
    assert [u["slug"] for u in res.json()["items"]] == ["hidden"] and res.headers["cache-control"] == "no-store"
    assert res.json()["items"][0]["active"] is False
    every = api.get("/api/v1/abroad/admin/universities", params={"limit": 200}).json()["items"]
    assert {u["slug"]: u["active"] for u in every}["kent"] is True
    assert "active" not in api.get("/api/v1/abroad/universities").json()["items"][0]  # public list stays lean


# ---------------------------------------------------------------- admin writes
def test_put_creates_then_partially_updates_without_dropping_unknown_fields(api, seeded):
    as_admin(SUPER)
    assert api.put("/api/v1/abroad/admin/universities/new-uni", json={"name": "New Uni"}).status_code == 400
    made = api.put("/api/v1/abroad/admin/universities/new-uni", json={"name": "New Uni", "country": "ireland"})
    assert made.status_code == 201 and made.json()["active"] is True and made.json()["createdAt"]

    res = api.put("/api/v1/abroad/admin/universities/keep", json={"city": "Leeds", "founded": 1904})
    assert res.status_code == 200
    stored = seeded.data[COL]["keep"]
    assert stored["city"] == "Leeds" and stored["legacyField"] == "from someone else" and stored["name"] == "Keep Me"
    assert stored["adminEdited"] == ["city", "founded"] and stored["updatedBy"] == "boss@pc.in"
    # the public list sees the change at once (cache dropped on write)
    assert api.get("/api/v1/abroad/universities/keep").json()["city"] == "Leeds"


def test_put_rejects_bad_input(api, seeded):
    as_admin(SUPER)
    url = "/api/v1/abroad/admin/universities/kent"
    assert api.put(url, json={}).status_code == 400
    assert api.put(url, json={"name": None}).status_code == 400
    assert api.put(url, json={"unknown": 1}).status_code == 422
    no_credit = {**WIKI_IMG, "credit": None}
    assert api.put(url, json={"coverImage": no_credit}).status_code == 422  # third-party images need attribution
    assert api.put(url, json={"coverImage": {**WIKI_IMG, "url": "http://insecure/x.jpg"}}).status_code == 422
    assert api.put("/api/v1/abroad/admin/universities/Bad Slug", json={"city": "x"}).status_code in (400, 404)


def test_soft_delete_hides_and_hard_delete_removes(api, seeded, monkeypatch):
    as_admin(SUPER)
    removed = []
    monkeypatch.setattr(media, "delete_prefix", lambda slug: removed.append(slug) or 0)
    soft = api.delete("/api/v1/abroad/admin/universities/kent")
    assert soft.json() == {"slug": "kent", "deleted": "soft"}
    assert seeded.data[COL]["kent"]["active"] is False and "active" in seeded.data[COL]["kent"]["adminEdited"]
    assert api.get("/api/v1/abroad/universities/kent").status_code == 404

    hard = api.delete("/api/v1/abroad/admin/universities/bond", params={"hard": True})
    assert hard.json()["deleted"] == "hard" and "bond" not in seeded.data[COL] and removed == ["bond"]
    assert api.delete("/api/v1/abroad/admin/universities/missing").status_code == 404


# ---------------------------------------------------------------- image upload
@pytest.fixture
def bucket(monkeypatch):
    uploaded = {}

    def put_public(path, data, content_type):
        uploaded[path] = (data, content_type)
        return f"https://storage.googleapis.com/test-bucket/{path}"

    monkeypatch.setattr(media, "put_public", put_public)
    return uploaded


def test_upload_cover_attaches_and_sniffs_type(api, seeded, bucket):
    as_admin(SUPER)
    res = api.post("/api/v1/abroad/admin/universities/kent/images",
                   data={"kind": "cover", "attach": "true"},
                   files={"file": ("photo.png", JPEG, "image/png")})  # the bytes decide, not the header
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["contentType"] == "image/jpeg" and body["path"].startswith("abroad/universities/kent/")
    assert body["path"].endswith(".jpg") and body["path"] in bucket
    assert seeded.data[COL]["kent"]["coverImage"]["url"] == body["url"]
    assert "coverImage" in seeded.data[COL]["kent"]["adminEdited"]


def test_upload_rejects_bad_files_and_full_gallery(api, seeded, bucket):
    as_admin(SUPER)
    url = "/api/v1/abroad/admin/universities/kent/images"
    assert api.post(url, data={"kind": "cover"}, files={"file": ("a.jpg", b"GIF89a....", "image/jpeg")}).status_code == 415
    assert api.post(url, data={"kind": "cover"}, files={"file": ("a.jpg", b"", "image/jpeg")}).status_code == 400
    big = JPEG + b"0" * media.MAX_BYTES
    assert api.post(url, data={"kind": "cover"}, files={"file": ("a.jpg", big, "image/jpeg")}).status_code == 413
    # a third-party upload without attribution is refused before anything is stored
    third = api.post(url, data={"kind": "cover", "source": "wikimedia"}, files={"file": ("a.jpg", JPEG, "image/jpeg")})
    assert third.status_code == 422 and not bucket

    seeded.data[COL]["kent"]["gallery"] = [WIKI_IMG] * 8
    full = api.post(url, data={"kind": "gallery", "attach": "true"}, files={"file": ("a.jpg", JPEG, "image/jpeg")})
    assert full.status_code == 409 and not bucket
    assert api.post("/api/v1/abroad/admin/universities/missing/images", data={"kind": "cover"},
                    files={"file": ("a.jpg", JPEG, "image/jpeg")}).status_code == 404


def test_upload_without_storage_config_is_503(api, seeded, monkeypatch):
    as_admin(SUPER)
    monkeypatch.delenv("BUCKET_NAME", raising=False)
    monkeypatch.delenv("ABROAD_MEDIA_BUCKET", raising=False)
    res = api.post("/api/v1/abroad/admin/universities/kent/images", data={"kind": "logo"},
                   files={"file": ("a.jpg", JPEG, "image/jpeg")})
    assert res.status_code == 503


def test_read_failure_retries_then_serves_last_good_copy(api, seeded, monkeypatch):
    assert api.get("/api/v1/abroad/countries").json()["total"] == 6  # a good read is remembered
    store.invalidate()
    calls = {"n": 0}
    real = store._read_all

    def flaky(db):
        calls["n"] += 1
        raise AttributeError("'_UnaryStreamMultiCallable' object has no attribute '_retry'")

    monkeypatch.setattr(store, "_read_all", flaky)
    res = api.get("/api/v1/abroad/countries")
    assert res.status_code == 200 and res.json()["total"] == 6 and calls["n"] == 2

    def once_then_ok(db):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("blip")
        return real(db)

    monkeypatch.setattr(store, "_read_all", once_then_ok)
    store.invalidate()
    assert api.get("/api/v1/abroad/countries").status_code == 200 and calls["n"] == 4


def test_read_failure_without_any_good_copy_is_an_error(api, seeded, monkeypatch):
    monkeypatch.setattr(store, "_last_good", None)
    monkeypatch.setattr(store, "_read_all", lambda db: (_ for _ in ()).throw(RuntimeError("down")))
    with pytest.raises(RuntimeError):
        api.get("/api/v1/abroad/countries")
