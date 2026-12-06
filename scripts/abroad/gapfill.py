"""Fill the cover / logo / description gaps of the seeded ``abroadUniversities`` documents.

    # 1. plan (network, read-only DB): writes the patch JSON, a review contact sheet and the logo files
    .venv/bin/python -m scripts.abroad.gapfill plan --manifest DATA/abroad-manifest-reviewed.json \\
        --cache-dir DATA/abroad-cache --out-dir DATA
    # 2. apply: dry run by default (reads live docs, prints what would be filled)
    .venv/bin/python -m scripts.abroad.gapfill apply --patch DATA/gapfill-patch.json
    # 2b. after plan: covers from other free sources (Openverse, then Commons full-text search) for the rest
    .venv/bin/python -m scripts.abroad.gapfill extra --manifest DATA/abroad-manifest-reviewed.json --out-dir DATA
    # 3. apply for real: backs up touched docs to DATA/backup-gapfill-<ts>.json, re-hosts images, updates docs
    .venv/bin/python -m scripts.abroad.gapfill apply --patch DATA/gapfill-patch.json --write

Sources (rules in ``gapfill_select.py``):
  * covers: the university's Commons category (and its building/campus/aerial sub-categories) - only CC0 / PD /
    CC BY / CC BY-SA photos with full attribution, exterior shots >=1200px landscape, nothing that names another
    institution, a satellite campus or another city; medium Wikidata matches that pass ``review_medium`` also
    contribute their P18 cover, P154 logo and Wikipedia description;
  * logos: Wikidata P154 (medium matches), else the official website: apple-touch-icon, high-res icon, header
    logo <img>, og:logo - stored as ``source: "other"`` with a trademark notice. SVG is used only if cairosvg is
    installed. Websites are fetched with a generic bot User-Agent, one request per second, robots.txt respected.
  * ``extra``: for universities still without a cover (also low/none Wikidata matches), Openverse (CC0 / PDM /
    CC BY / CC BY-SA, commercial use; 1 request per 2 s) and then Commons full-text search. The photo's title, tags
    or description must contain the university's full name; the same cover rules apply. No Flickr key is used
    unless one is configured (none is), and nothing is taken from the universities' own websites.
``apply`` only fills ``coverImage``, ``logo`` and ``description`` (+ ``descriptionSource``) where the live field is
empty and not in ``adminEdited``; nothing else on the document changes (Firestore ``update``). Images are re-hosted
to ``abroad/universities/{slug}/{uuid}.webp`` exactly like ``seed_universities --write``.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import re
import sys
import time
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from scripts.abroad.collect_images import (
    COMMONS_API, EXTMETA, WIKIDATA_API, Http, candidate_from, chunks, clean_html, name_variants,
)
from scripts.abroad.gapfill_select import (
    BAD_CATEGORY, fields_to_fill, is_empty, logo_candidates, logo_problem, name_tokens, pick_cover,
    names_university, openverse_candidate, review_medium, stored_image, subject_problem,
    website_logo_image,
)
from scripts.abroad.seed_source import DEFAULT_SOURCE, load_seed
from scripts.abroad.seed_universities import COLLECTION, USER_AGENT, image_from, now_iso

ROBOTS_AGENT = "ProCounselBot"
EXTRA_META = EXTMETA + "|ImageDescription|ObjectName|Categories|GPSLatitude|GPSLongitude|DateTimeOriginal"
SUBCAT_OK = r"(?i)building|campus|aerial|exterior|architecture|quad|grounds|views? of"
MAX_PAGE, MAX_IMAGE = 3_000_000, 2_000_000


# ---------------------------------------------------------------- polite HTTP (1 req/s, cached, robots)
class Polite:
    def __init__(self, cache_dir: Path, interval: float = 1.0) -> None:
        self.cache_dir = cache_dir
        self.interval = interval
        self.client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(20, connect=10),
                                   follow_redirects=True)
        self.last = 0.0
        self.requests = 0
        self.robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _wait(self) -> None:
        delay = self.last + self.interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last = time.monotonic()
        self.requests += 1

    def _path(self, key: str, ext: str) -> Path:
        digest = hashlib.sha1(key.encode()).hexdigest()
        return self.cache_dir / digest[:2] / f"{digest}.{ext}"

    def get_json(self, url: str, params: dict[str, Any], *, mediawiki: bool = True, interval: float | None = None
                 ) -> Any:
        if mediawiki:
            params = {**params, "format": "json", "formatversion": "2", "maxlag": "5"}
        path = self._path(url + json.dumps(params, sort_keys=True), "json")
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        delay = 2.0
        for _ in range(5):
            self._wait()
            if interval and interval > self.interval:
                time.sleep(interval - self.interval)  # e.g. Openverse anonymous use: 1 request / 2 s
            try:
                response = self.client.get(url, params=params)
            except httpx.TransportError:
                time.sleep(delay)
                delay *= 2
                continue
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict) and (data.get("error") or {}).get("code") == "maxlag":
                    time.sleep(5)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data), encoding="utf-8")
                return data
            if response.status_code in (429, 500, 502, 503, 504):
                time.sleep(float(response.headers.get("Retry-After") or delay))
                delay = min(delay * 2, 60)
                continue
            response.raise_for_status()
        raise RuntimeError(f"{url}: gave up")

    def allowed(self, url: str) -> bool:
        parts = urlparse(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self.robots:
            path = self._path(host + "/robots.txt", "txt")
            text: str | None
            if path.exists():
                text = path.read_text(encoding="utf-8")
            else:
                self._wait()
                try:
                    response = self.client.get(host + "/robots.txt")
                    code = response.status_code
                    # Like urllib.robotparser: 401/403 = everything disallowed, other 4xx = no rules, 5xx = unreachable.
                    text = response.text[:500_000] if code == 200 else "" if 400 <= code < 500 and code not in (
                        401, 403) else None
                except httpx.HTTPError:
                    text = None
                if text is not None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
            if text is None:
                self.robots[host] = None  # unreachable / 5xx: treat the site as off limits
            else:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(text.splitlines())
                self.robots[host] = parser
        parser = self.robots[host]
        return parser is not None and parser.can_fetch(ROBOTS_AGENT, url)

    def fetch(self, url: str, limit: int, kind: str) -> tuple[str, bytes, str] | None:
        """(final url, body, content type) or None. Cached on disk; robots.txt checked for every URL."""
        meta = self._path(url, "meta.json")
        if meta.exists():
            info = json.loads(meta.read_text(encoding="utf-8"))
            if info.get("error"):
                return None
            return info["url"], self._path(url, "bin").read_bytes(), info["type"]
        if not self.allowed(url):
            self._store_error(meta, "robots.txt disallows")
            return None
        self._wait()
        try:
            with self.client.stream("GET", url, headers={"Accept": "text/html" if kind == "page" else "image/*"}) \
                    as response:
                final = str(response.url)
                if response.status_code != 200:
                    self._store_error(meta, f"HTTP {response.status_code}")
                    return None
                if final != url and not self.allowed(final):
                    self._store_error(meta, "robots.txt disallows redirect target")
                    return None
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > limit:
                        self._store_error(meta, "too large")
                        return None
                ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
        except httpx.HTTPError as error:
            self._store_error(meta, type(error).__name__)
            return None
        meta.parent.mkdir(parents=True, exist_ok=True)
        self._path(url, "bin").write_bytes(body)
        meta.write_text(json.dumps({"url": final, "type": ctype}), encoding="utf-8")
        return final, body, ctype

    @staticmethod
    def _store_error(meta: Path, error: str) -> None:
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"error": error}), encoding="utf-8")


# ---------------------------------------------------------------- covers
def category_pages(http: Http, category: str) -> list[dict[str, Any]]:
    """Same request as collect_images.category_gallery, so it is served from the existing cache."""
    data = http.get_json(COMMONS_API, {"action": "query", "generator": "categorymembers",
                                       "gcmtitle": f"Category:{category}", "gcmtype": "file", "gcmlimit": "40",
                                       "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
                                       "iiurlwidth": "1600", "iiextmetadatafilter": EXTMETA})
    return data.get("query", {}).get("pages", [])


def subcategories(polite: Polite, category: str) -> list[str]:
    data = polite.get_json(COMMONS_API, {"action": "query", "list": "categorymembers", "cmtype": "subcat",
                                         "cmtitle": f"Category:{category}", "cmlimit": "50"})
    names = [m["title"].removeprefix("Category:") for m in data.get("query", {}).get("categorymembers", [])]
    return [n for n in names if re.search(SUBCAT_OK, n) and not BAD_CATEGORY.search(n)][:3]


def enrich(polite: Polite, candidates: list[dict[str, Any]]) -> None:
    """Add description, categories, GPS, date and a 330px thumb from Commons (one request per 40 files)."""
    by_file = {c["file"]: c for c in candidates}
    for batch in chunks(sorted(by_file), 40):
        data = polite.get_json(COMMONS_API, {"action": "query", "prop": "imageinfo", "titles": "|".join(batch),
                                             "iiprop": "url|extmetadata", "iiurlwidth": "330",
                                             "iiextmetadatafilter": EXTRA_META, "iiextmetadatalanguage": "en"})
        for page in data.get("query", {}).get("pages", []):
            candidate = by_file.get(page.get("title"))
            if not candidate or not page.get("imageinfo"):
                continue
            info = page["imageinfo"][0]
            meta = info.get("extmetadata") or {}
            value = lambda key: (meta.get(key) or {}).get("value")  # noqa: E731
            candidate["description"] = clean_html(value("ImageDescription"), 400) or None
            candidate["objectName"] = clean_html(value("ObjectName"), 200) or None
            candidate["categories"] = [c for c in str(value("Categories") or "").split("|") if c]
            candidate["dateTaken"] = clean_html(value("DateTimeOriginal"), 40) or None
            candidate["preview"] = info.get("thumburl")
            try:
                candidate["geo"] = (float(value("GPSLatitude")), float(value("GPSLongitude")))
            except (TypeError, ValueError):
                candidate["geo"] = None


def commons_candidates(pages: list[dict[str, Any]], seen: set[str]) -> list[dict[str, Any]]:
    out = []
    for page in pages:
        if page.get("title") in seen:
            continue
        seen.add(page.get("title"))
        candidate, _ = candidate_from(page, "cover", "commons-category")
        if candidate:
            out.append(candidate)
    return out


def find_cover(http: Http, polite: Polite, category: str, ctx: dict[str, Any]) -> dict[str, Any]:
    seen: set[str] = set()
    candidates = commons_candidates(category_pages(http, category), seen)
    if http.requests:  # a cache miss went to the network: keep to 1 req/s
        time.sleep(1)
        http.requests = 0
    enrich(polite, candidates)
    best, rejected = pick_cover(candidates, ctx)
    searched = [category]
    if best is None:
        for sub in subcategories(polite, category):
            searched.append(sub)
            more = commons_candidates(polite.get_json(COMMONS_API, {
                "action": "query", "generator": "categorymembers", "gcmtitle": f"Category:{sub}",
                "gcmtype": "file", "gcmlimit": "40", "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": "1600", "iiextmetadatafilter": EXTMETA}).get("query", {}).get("pages", []), seen)
            enrich(polite, more)
            best, rejected_more = pick_cover(more, ctx)
            rejected += rejected_more
            candidates += more
            if best:
                break
    return {"best": best, "rejected": rejected, "considered": len(candidates), "categories": searched}


# ---------------------------------------------------------------- logos
def _svg_to_png(data: bytes) -> bytes | None:
    try:
        import cairosvg  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        return cairosvg.svg2png(bytestring=data, output_width=512)
    except Exception:  # noqa: BLE001
        return None


def inspect_logo(data: bytes) -> tuple[bytes, int, int, int] | str:
    """PNG bytes (≤512px, RGBA), original width/height and colour count; or a problem string."""
    from PIL import Image, UnidentifiedImageError

    head = data[:400].lstrip().lower()
    if head.startswith(b"<?xml") or b"<svg" in head:
        png = _svg_to_png(data)
        if png is None:
            return "svg (cairosvg not installed)"
        data = png
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format == "ICO":
                img.size = max(img.info.get("sizes") or [img.size])  # type: ignore[misc]
            width, height = img.size
            rgba = img.convert("RGBA")
            alpha = rgba.getchannel("A").getextrema()
            colors = rgba.getcolors(4096)
            count = len(colors) if colors is not None else 4096
            if alpha[1] == 0:
                count = 1
            rgba.thumbnail((512, 512))
            out = io.BytesIO()
            rgba.save(out, "PNG", optimize=True)
            return out.getvalue(), width, height, count
    except (UnidentifiedImageError, OSError, ValueError) as error:
        return f"not an image ({type(error).__name__})"


def find_logo(polite: Polite, website: str, name: str, slug: str, logo_dir: Path) -> dict[str, Any]:
    tried: list[dict[str, str]] = []
    page = polite.fetch(website, MAX_PAGE, "page")
    if page is None:
        return {"logo": None, "tried": [{"url": website, "reason": "homepage not fetched (robots/HTTP/timeout)"}]}
    page_url, body, ctype = page
    if "html" not in ctype and b"<html" not in body[:2000].lower():
        return {"logo": None, "tried": [{"url": page_url, "reason": f"homepage is not HTML ({ctype})"}]}
    text = body.decode("utf-8", "replace")
    for candidate in logo_candidates(text, page_url)[:5]:
        got = polite.fetch(candidate["url"], MAX_IMAGE, "image")
        if got is None:
            tried.append({"url": candidate["url"], "kind": candidate["kind"], "reason": "not fetched"})
            continue
        result = inspect_logo(got[1])
        if isinstance(result, str):
            tried.append({"url": candidate["url"], "kind": candidate["kind"], "reason": result})
            continue
        png, width, height, colors = result
        problem = logo_problem(width, height, colors=colors, url=got[0])
        if problem:
            tried.append({"url": candidate["url"], "kind": candidate["kind"], "reason": problem})
            continue
        logo_dir.mkdir(parents=True, exist_ok=True)
        (logo_dir / f"{slug}.png").write_bytes(png)
        image = website_logo_image(name, got[0], page_url, width, height)
        return {"logo": image, "kind": candidate["kind"], "localFile": f"gapfill-logos/{slug}.png", "tried": tried}
    return {"logo": None, "tried": tried or [{"url": page_url, "reason": "no logo candidates in the page"}]}


# ---------------------------------------------------------------- plan
def live_docs() -> dict[str, dict[str, Any]]:
    from api.db import get_db
    from api.db.firebase import DB_TIMEOUT

    query = get_db().collection(COLLECTION).select(["name", "coverImage", "logo", "description", "adminEdited"])
    return {s.id: s.to_dict() or {} for s in query.stream(timeout=DB_TIMEOUT * 6)}


def preview_of(url: str | None) -> str | None:
    """330px Wikimedia thumbnail of a stored Wikimedia thumb URL (for the contact sheet)."""
    return re.sub(r"/\d+px-", "/330px-", url) if url and "/thumb/" in url else url


def plan(args: argparse.Namespace) -> int:
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))["universities"]
    seed = {u["slug"]: u for u in load_seed(args.source)}
    live = live_docs()
    http = Http(args.cache_dir, 1)
    polite = Polite(args.out_dir / "gapfill-cache")
    logo_dir = args.out_dir / "gapfill-logos"
    only = set(args.only.split(",")) if args.only else None

    # Medium matches: the candidate each was "ambiguous with" (label + description).
    alt_ids = sorted({m["reason"].split("ambiguous with ")[1].split()[0] for r in manifest.values()
                      for m in [r["match"]] if m["confidence"] == "medium" and "ambiguous with " in m["reason"]})
    alts: dict[str, dict[str, str]] = {}
    for batch in chunks(alt_ids, 40):
        data = polite.get_json(WIKIDATA_API, {"action": "wbgetentities", "ids": "|".join(batch),
                                              "props": "labels|descriptions", "languages": "en"})
        for qid, entity in data.get("entities", {}).items():
            alts[qid] = {"label": (entity.get("labels", {}).get("en") or {}).get("value") or "",
                         "description": (entity.get("descriptions", {}).get("en") or {}).get("value") or ""}

    entries, medium = [], []
    for slug, row in manifest.items():
        if only and slug not in only:
            continue
        doc = live.get(slug)
        match = row["match"]
        if doc is None:
            continue
        confidence = match["confidence"]
        if confidence == "medium":
            alt_id = match["reason"].split("ambiguous with ")[1].split()[0] if "ambiguous with " in match["reason"] \
                else None
            accepted, why = review_medium(row["name"], row["country"], match, row["fields"].get("city"),
                                          alts.get(alt_id) if alt_id else None)
            medium.append({"slug": slug, "name": row["name"], "country": row["country"], "label": match["label"],
                           "qid": match["qid"], "wikidataDescription": match.get("description"),
                           "matchReason": match["reason"], "accepted": accepted, "verdict": why})
            if not accepted:
                continue
        elif confidence != "high":
            continue
        fields, images = row.get("fields") or {}, row.get("images") or {}
        entry: dict[str, Any] = {"slug": slug, "name": row["name"], "country": row["country"],
                                 "confidence": confidence, "qid": match["qid"], "patch": {}, "review": {}}
        print(f"- {slug}", file=sys.stderr, flush=True)
        if is_empty(doc.get("coverImage")):
            cover = images.get("cover") if confidence == "medium" else None
            if cover and subject_problem(cover):
                entry["review"]["coverSkipped"] = {"file": cover.get("file"), "reason": subject_problem(cover)}
                cover = None
            if cover:
                entry["patch"]["coverImage"] = image_from(cover)
                entry["review"]["cover"] = {"origin": cover.get("origin"), "file": cover.get("file"),
                                            "preview": preview_of(cover.get("thumbUrl"))}
            elif fields.get("commonsCategory"):
                ctx = {"own": name_tokens(row["name"], match.get("label")), "city": fields.get("city"),
                       "campuses": (seed.get(slug) or {}).get("campuses") or [],
                       "coords": (fields["coordinates"]["lat"], fields["coordinates"]["lng"])
                       if fields.get("coordinates") else None}
                found = find_cover(http, polite, fields["commonsCategory"], ctx)
                best = found["best"]
                if best:
                    entry["patch"]["coverImage"] = image_from(best)
                entry["review"]["cover"] = {
                    "origin": "commons-category", "file": best and best["file"], "score": best and best["score"],
                    "preview": best and (best.get("preview") or preview_of(best.get("thumbUrl"))),
                    "description": best and best.get("description"), "categories": found["categories"],
                    "considered": found["considered"], "rejected": found["rejected"][:12],
                }
        if is_empty(doc.get("logo")):
            if images.get("logo"):
                logo = images["logo"]
                entry["patch"]["logo"] = image_from(logo)
                entry["review"]["logo"] = {"origin": "wikidata:P154", "file": logo.get("file"),
                                           "preview": logo.get("thumbUrl")}
            elif fields.get("website") and not args.no_logos:
                found = find_logo(polite, fields["website"], row["name"], slug, logo_dir)
                if found["logo"]:
                    entry["patch"]["logo"] = found["logo"]
                    entry["patch"]["logoFile"] = found["localFile"]
                entry["review"]["logo"] = {"origin": f"website:{found.get('kind')}" if found["logo"] else "website",
                                           "preview": found.get("localFile"), "website": fields["website"],
                                           "tried": found["tried"]}
        if is_empty(doc.get("description")) and fields.get("description"):
            entry["patch"]["description"] = fields["description"]
            entry["patch"]["descriptionSource"] = fields.get("descriptionSource")
        if entry["patch"] or entry["review"]:
            entries.append(entry)

    patch = {"generatedAt": now_iso(), "manifest": str(args.manifest), "medium": medium, "entries": entries}
    patch_path = args.out_dir / "gapfill-patch.json"
    patch_path.write_text(json.dumps(patch, indent=1, ensure_ascii=False), encoding="utf-8")
    review_path = args.out_dir / "gapfill-review.html"
    review_path.write_text(review_html(patch), encoding="utf-8")
    summary = {
        "entries": len(entries),
        "cover": sum(1 for e in entries if e["patch"].get("coverImage")),
        "coverFromCategory": sum(1 for e in entries if e["patch"].get("coverImage")
                                 and e["review"].get("cover", {}).get("origin") == "commons-category"),
        "logo": sum(1 for e in entries if e["patch"].get("logo")),
        "logoFromWebsite": sum(1 for e in entries if (e["patch"].get("logo") or {}).get("source") == "other"),
        "description": sum(1 for e in entries if e["patch"].get("description")),
        "mediumAccepted": sum(1 for m in medium if m["accepted"]), "mediumExcluded": sum(1 for m in medium
                                                                                        if not m["accepted"]),
        "requests": polite.requests,
    }
    print(json.dumps(summary, indent=1))
    print(f"patch: {patch_path}\nreview: {review_path}", file=sys.stderr)
    return 0


def review_html(patch: dict[str, Any]) -> str:
    esc = lambda v: html.escape(str(v if v is not None else ""))  # noqa: E731
    rows = []
    for e in sorted(patch["entries"], key=lambda e: (e["country"], e["name"])):
        p, r = e["patch"], e["review"]
        cover, logo = p.get("coverImage"), p.get("logo")
        rc, rl = r.get("cover") or {}, r.get("logo") or {}
        cover_cell = (f'<a href="{esc(cover["sourceUrl"])}"><img class=c src="{esc(rc.get("preview"))}"></a>'
                      f'<div class=s>{esc(rc.get("file") or "")}<br>{esc(cover["credit"])} · {esc(cover["license"])}'
                      f' · {esc(rc.get("origin"))}{" · score " + esc(rc.get("score")) if rc.get("score") else ""}</div>'
                      if cover else
                      f'<div class=miss>no cover{" — " + esc(len(rc.get("rejected") or [])) + " rejected" if rc else ""}'
                      f'</div>' + "".join(f'<div class=s>✗ {esc(x["file"])}: {esc(x["reason"])}</div>'
                                         for x in (rc.get("rejected") or [])[:4]))
        logo_cell = (f'<img class=l src="{esc(rl.get("preview"))}"><div class=s>{esc(logo["credit"])} · '
                     f'{esc(logo["license"])}<br><a href="{esc(logo["sourceUrl"])}">{esc(rl.get("origin"))}</a></div>'
                     if logo else
                     f'<div class=miss>no logo</div>' + "".join(f'<div class=s>✗ {esc(x.get("kind", ""))} '
                                                                f'{esc(x["url"])[:90]}: {esc(x["reason"])}</div>'
                                                                for x in (rl.get("tried") or [])[:4]))
        desc = p.get("description")
        rows.append(f"<tr><td><b>{esc(e['name'])}</b><div class=s>{esc(e['country'])} · {esc(e['slug'])} · "
                    f"{esc(e['confidence'])} · <a href='https://www.wikidata.org/wiki/{esc(e['qid'])}'>{esc(e['qid'])}"
                    f"</a></div></td><td>{cover_cell}</td><td>{logo_cell}</td>"
                    f"<td class=s>{esc(desc[:240]) + '…' if desc else ''}</td></tr>")
    medium_rows = "".join(
        f"<tr><td>{'✓' if m['accepted'] else '✗'}</td><td>{esc(m['name'])} ({esc(m['country'])})</td>"
        f"<td>{esc(m['label'])} <a href='https://www.wikidata.org/wiki/{esc(m['qid'])}'>{esc(m['qid'])}</a><div class=s>"
        f"{esc(m['wikidataDescription'])}</div></td><td class=s>{esc(m['matchReason'])}</td>"
        f"<td class=s>{esc(m['verdict'])}</td></tr>" for m in sorted(patch["medium"], key=lambda m: not m["accepted"]))
    excluded_rows = "".join(
        f"<tr><td>{esc(e['name'])}<div class=s>{esc(e['slug'])}</div></td><td>{esc(field)}</td><td>"
        + (f"<img class={'c' if field == 'coverImage' else 'l'} src='{esc(x.get('preview'))}'>" if x.get("preview")
           else "")
        + f"<div class=s>{esc((x['value'] or {}).get('sourceUrl') if isinstance(x['value'], dict) else '')}</div></td>"
        f"<td>{esc(x['reason'])}</td></tr>"
        for e in sorted(patch["entries"], key=lambda e: e["slug"]) for field, x in (e.get("excludedPatch") or {}).items())
    n_cover = sum(1 for e in patch["entries"] if e["patch"].get("coverImage"))
    n_logo = sum(1 for e in patch["entries"] if e["patch"].get("logo"))
    n_desc = sum(1 for e in patch["entries"] if e["patch"].get("description"))
    return f"""<!DOCTYPE html><html><head><meta charset=utf-8><title>Abroad gap-fill review</title><style>
body{{font:14px system-ui,sans-serif;margin:20px;color:#222}} table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid #ddd;padding:6px;vertical-align:top;text-align:left}}
img.c{{width:330px;height:200px;object-fit:cover;border-radius:4px;background:#eee}}
img.l{{max-width:120px;max-height:120px;background:repeating-conic-gradient(#eee 0 25%,#fff 0 50%) 0 0/16px 16px}}
.s{{font-size:12px;color:#555;max-width:420px;overflow-wrap:anywhere}} .miss{{color:#b00;font-weight:600}}
</style></head><body><h1>Abroad universities: gap-fill review</h1>
<p>Generated {esc(patch['generatedAt'])}. Proposed: {n_cover} covers, {n_logo} logos, {n_desc} descriptions
(only for documents where the field is empty today).</p>
<h2>Medium Wikidata matches ({sum(m['accepted'] for m in patch['medium'])} used,
{sum(not m['accepted'] for m in patch['medium'])} excluded)</h2>
<table><tr><th></th><th>Our university</th><th>Wikidata item</th><th>Match</th><th>Verdict</th></tr>{medium_rows}</table>
<h2>Excluded after review ({len(patch.get('excluded') or [])})</h2>
<table><tr><th>University</th><th>Field</th><th>Proposal</th><th>Reason</th></tr>{excluded_rows}</table>
<h2>Universities</h2><table><tr><th>University</th><th>Cover</th><th>Logo</th><th>Description</th></tr>
{''.join(rows)}</table></body></html>"""



# ---------------------------------------------------------------- extra: other free sources for still-missing covers
OPENVERSE_API = "https://api.openverse.org/v1/images/"


def openverse_search(polite: Polite, query: str) -> list[dict[str, Any]]:
    data = polite.get_json(OPENVERSE_API, {"q": query, "license_type": "commercial", "license": "cc0,pdm,by,by-sa",
                                           "page_size": "20", "mature": "false"}, mediawiki=False, interval=2.0)
    out = []
    for result in data.get("results", []):
        candidate, _ = openverse_candidate(result)
        if candidate:
            out.append(candidate)
    return out


def commons_search(polite: Polite, query: str) -> list[dict[str, Any]]:
    data = polite.get_json(COMMONS_API, {"action": "query", "generator": "search", "gsrsearch": query,
                                         "gsrnamespace": "6", "gsrlimit": "20", "prop": "imageinfo",
                                         "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "1600",
                                         "iiextmetadatafilter": EXTRA_META, "iiextmetadatalanguage": "en"})
    out = []
    for page in data.get("query", {}).get("pages", []):
        candidate, _ = candidate_from(page, "cover", "commons-search")
        if not candidate:
            continue
        meta = page["imageinfo"][0].get("extmetadata") or {}
        value = lambda key: (meta.get(key) or {}).get("value")  # noqa: E731
        candidate.update({
            "description": clean_html(value("ImageDescription"), 400) or None,
            "objectName": clean_html(value("ObjectName"), 200) or None,
            "categories": [c for c in str(value("Categories") or "").split("|") if c],
            "dateTaken": clean_html(value("DateTimeOriginal"), 40) or None,
            "preview": preview_of(candidate.get("thumbUrl")), "imageSource": "wikimedia",
        })
        try:
            candidate["geo"] = (float(value("GPSLatitude")), float(value("GPSLongitude")))
        except (TypeError, ValueError):
            candidate["geo"] = None
        out.append(candidate)
    return out


def extra(args: argparse.Namespace) -> int:
    """Covers from Openverse, then Commons full-text search, for every university still without one."""
    patch_path = args.out_dir / "gapfill-patch.json"
    patch = json.loads(patch_path.read_text(encoding="utf-8"))
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))["universities"]
    seed = {u["slug"]: u for u in load_seed(args.source)}
    live = live_docs()
    polite = Polite(args.out_dir / "gapfill-cache")
    by_slug = {e["slug"]: e for e in patch["entries"]}
    accepted_medium = {m["slug"] for m in patch["medium"] if m["accepted"]}
    only = set(args.only.split(",")) if args.only else None
    found_count = 0
    targets = [slug for slug, doc in sorted(live.items()) if is_empty(doc.get("coverImage"))
               and not (by_slug.get(slug) or {}).get("patch", {}).get("coverImage") and (not only or slug in only)]
    print(f"{len(targets)} universities still without a cover", file=sys.stderr)
    for slug in targets:
        row = manifest.get(slug) or {}
        match = row.get("match") or {}
        trusted = match.get("confidence") == "high" or slug in accepted_medium
        fields = (row.get("fields") or {}) if trusted else {}
        name = row.get("name") or live[slug].get("name") or slug
        full, _short = name_variants(name)  # short forms ("University of Redlands") would admit other campuses
        names = full + ([match["label"]] if trusted and match.get("label") else [])
        ctx = {"own": name_tokens(name, match.get("label") if trusted else None), "city": fields.get("city"),
               "campuses": (seed.get(slug) or {}).get("campuses") or [],
               "coords": (fields["coordinates"]["lat"], fields["coordinates"]["lng"])
               if fields.get("coordinates") else None}
        print(f"- {slug}", file=sys.stderr, flush=True)
        best, rejected, considered = None, [], 0
        searches = [("openverse", lambda q: openverse_search(polite, q), [name, f"{name} campus"]),
                    ("commons-search", lambda q: commons_search(polite, q),
                     [f'"{name}" campus', f'"{name}" building'])]
        seen: set[str] = set(patch.get("blockedSources") or [])  # photos a reviewer already turned down
        for _source, search, queries in searches:
            for query in queries:
                candidates = [c for c in search(query) if c["sourceUrl"] not in seen]
                seen |= {c["sourceUrl"] for c in candidates}
                considered += len(candidates)
                named = []
                for candidate in candidates:
                    if names_university(candidate, names):
                        named.append(candidate)
                    else:
                        rejected.append({"file": candidate["file"], "reason": "does not name the university"})
                best, more = pick_cover(named, ctx)
                rejected += more
                if best:
                    break
            if best:
                break
        entry = by_slug.get(slug)
        if entry is None:
            entry = {"slug": slug, "name": name, "country": row.get("country") or live[slug].get("country"),
                     "confidence": match.get("confidence") or "none", "qid": match.get("qid"), "patch": {},
                     "review": {}}
            patch["entries"].append(entry)
            by_slug[slug] = entry
        if best:
            found_count += 1
            entry["patch"]["coverImage"] = stored_image(best)
        entry["review"]["cover"] = {
            "origin": best["origin"] if best else "openverse+commons-search", "file": best and best["file"],
            "score": best and best["score"], "preview": best and best.get("preview"),
            "description": best and best.get("description"), "considered": considered,
            "rejected": [r for r in rejected if r["reason"] != "does not name the university"][:8]
            + [r for r in rejected if r["reason"] == "does not name the university"][:4],
            **({"previous": (entry.get("review") or {}).get("cover")} if (entry.get("review") or {}).get("cover")
               else {}),
        }
    patch["extraGeneratedAt"] = now_iso()
    patch_path.write_text(json.dumps(patch, indent=1, ensure_ascii=False), encoding="utf-8")
    (args.out_dir / "gapfill-review.html").write_text(review_html(patch), encoding="utf-8")
    print(json.dumps({"stillWithoutCover": len(targets), "found": found_count, "requests": polite.requests}, indent=1))
    return 0


# ---------------------------------------------------------------- exclude (reviewer verdicts)
def exclude(args: argparse.Namespace) -> int:
    """Turn down proposed fields after looking at the contact sheet. ``--list`` is a JSON array of
    {"slug", "field": "coverImage"|"logo"|"description", "reason"}. The proposal moves to ``excludedPatch`` (still
    shown on the sheet), its source is blocked for ``extra``, and ``apply`` never writes it."""
    patch_path = args.out_dir / "gapfill-patch.json"
    patch = json.loads(patch_path.read_text(encoding="utf-8"))
    by_slug = {e["slug"]: e for e in patch["entries"]}
    verdicts = json.loads(args.list.read_text(encoding="utf-8"))
    patch.setdefault("excluded", [])
    blocked = set(patch.get("blockedSources") or [])
    done = 0
    for verdict in verdicts:
        entry = by_slug.get(verdict["slug"])
        value = entry and entry["patch"].pop(verdict["field"], None)
        if not value:
            print(f"  {verdict['slug']}: no proposed {verdict['field']}", file=sys.stderr)
            continue
        if verdict["field"] == "logo":
            entry["patch"].pop("logoFile", None)
        if isinstance(value, dict) and value.get("sourceUrl") and verdict["field"] == "coverImage":
            blocked.add(value["sourceUrl"])
        entry.setdefault("excludedPatch", {})[verdict["field"]] = {
            "value": value, "reason": verdict["reason"],
            "preview": ((entry.get("review") or {}).get("cover" if verdict["field"] == "coverImage" else "logo")
                        or {}).get("preview")}
        patch["excluded"].append({"slug": verdict["slug"], "field": verdict["field"], "reason": verdict["reason"],
                                  "url": value.get("url") if isinstance(value, dict) else None,
                                  "sourceUrl": value.get("sourceUrl") if isinstance(value, dict) else None})
        done += 1
    patch["blockedSources"] = sorted(blocked)
    patch_path.write_text(json.dumps(patch, indent=1, ensure_ascii=False), encoding="utf-8")
    (args.out_dir / "gapfill-review.html").write_text(review_html(patch), encoding="utf-8")
    print(f"excluded {done} proposals")
    return 0


# ---------------------------------------------------------------- apply
def apply(args: argparse.Namespace) -> int:
    from api.db import get_db
    from api.db.firebase import DB_TIMEOUT

    patch = json.loads(args.patch.read_text(encoding="utf-8"))
    base = args.patch.parent
    db = get_db()
    live = live_docs()
    exclude = set(args.exclude.split(",")) if args.exclude else set()
    # Safety net: ``exclude`` already removed rejected proposals; never write one that is back with the same URL.
    excluded_urls = {(x["slug"], x["field"], x.get("url")) for x in patch.get("excluded") or [] if x.get("url")}
    plans = []
    for entry in patch["entries"]:
        if entry["slug"] in exclude:
            continue
        proposed = {k: v for k, v in entry["patch"].items()
                    if (entry["slug"], k, v.get("url") if isinstance(v, dict) else None) not in excluded_urls}
        updates = fields_to_fill(live.get(entry["slug"]), proposed)
        if updates:
            plans.append((entry, updates))
    counts = {f: sum(1 for _, u in plans if f in u) for f in ("coverImage", "logo", "description")}
    print(json.dumps({"mode": "write" if args.write else "dry-run", "documents": len(plans), **counts}, indent=1))
    for entry, updates in plans:
        print(f"  {entry['slug']}: {', '.join(k for k in updates if k != 'descriptionSource')}")
    if not args.write:
        print("dry run: nothing written.", file=sys.stderr)
        return 0

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = base / f"backup-gapfill-{stamp}.json"
    backup.write_text(json.dumps({e["slug"]: live.get(e["slug"]) for e, _ in plans}, indent=1, default=str,
                                 ensure_ascii=False), encoding="utf-8")
    print(f"backup of {len(plans)} documents: {backup}", file=sys.stderr)

    from scripts.abroad.seed_universities import Rehoster

    hoster = Rehoster()
    written, failed = 0, []
    for entry, updates in plans:
        slug = entry["slug"]
        try:
            if "coverImage" in updates:
                updates["coverImage"] = hoster.rehost(slug, updates["coverImage"], "cover")
            if "logo" in updates:
                logo = dict(updates["logo"])
                if logo.get("source") == "wikimedia":
                    updates["logo"] = hoster.rehost(slug, logo, "logo")
                else:
                    raw = (base / entry["patch"]["logoFile"]).read_bytes()
                    url, width, height = hoster.put_logo_bytes(slug, logo["url"], raw)
                    updates["logo"] = {**logo, "url": url, "width": width, "height": height}
        except Exception as error:  # noqa: BLE001 - one bad image must not stop the run
            failed.append(f"{slug}: {error}")
            print(f"  {slug}: image re-host failed ({error}); skipping its images", file=sys.stderr)
            for field in ("coverImage", "logo"):
                if field in updates and "storage.googleapis.com" not in str(updates[field].get("url")):
                    del updates[field]  # never store a hot-linked third-party URL
        ref = db.collection(COLLECTION).document(slug)
        fresh = ref.get(timeout=DB_TIMEOUT).to_dict() or {}
        allowed = fields_to_fill(fresh, updates)  # re-check right before writing (an admin may have edited)
        if not allowed:
            continue
        ref.update({**allowed, "updatedAt": now_iso(), "updatedBy": "seed-gapfill"}, timeout=DB_TIMEOUT)
        written += 1
        time.sleep(0.05)
    print(f"updated {written} documents, uploaded {hoster.uploaded} image objects, {len(failed)} failures.")
    for line in failed:
        print("  " + line)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Fill cover/logo/description gaps of abroadUniversities.")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan", help="collect candidates (network; reads live docs) and write patch + review page")
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--cache-dir", type=Path, required=True, help="collect_images.py cache (Commons categories)")
    p.add_argument("--out-dir", type=Path, required=True, help="data folder outside the repo")
    p.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    p.add_argument("--only", help="comma-separated slugs")
    p.add_argument("--no-logos", action="store_true", help="skip official-website logo fetching")
    x = sub.add_parser("extra", help="after plan: covers from Openverse / Commons search for the rest")
    x.add_argument("--manifest", type=Path, required=True)
    x.add_argument("--out-dir", type=Path, required=True)
    x.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    x.add_argument("--only", help="comma-separated slugs")
    e = sub.add_parser("exclude", help="record reviewer exclusions (JSON list of slug/field/reason)")
    e.add_argument("--out-dir", type=Path, required=True)
    e.add_argument("--list", type=Path, required=True)
    a = sub.add_parser("apply", help="fill empty fields from the patch (dry run unless --write)")
    a.add_argument("--patch", type=Path, required=True)
    a.add_argument("--exclude", help="comma-separated slugs to leave out")
    a.add_argument("--write", action="store_true", help="write to Firestore and the bucket (REAL DATA)")
    args = parser.parse_args()
    return {"plan": plan, "extra": extra, "exclude": exclude, "apply": apply}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
