"""Collect facts and freely licensed campus images for the study-abroad universities (read-only, public APIs).

    .venv/bin/python -m scripts.abroad.collect_images --cache-dir /tmp/abroad-cache --out /tmp/abroad-manifest.json
    .venv/bin/python -m scripts.abroad.collect_images --only university-of-kent,bond-university --out /tmp/m.json

Sources, and nothing else:
  * Wikidata (match by name + country): P18 image, P154 logo, P856 official website, P571 inception,
    P159 / P131 location (city), P373 Commons category, P625 coordinates, P8592 aerial view,
    P3451 nighttime view, P5775 interior image, and the English Wikipedia sitelink.
  * English Wikipedia: the plain-text lead section, for ``description`` (CC BY-SA 4.0, attribution kept).
  * Wikimedia Commons: imageinfo + extmetadata of every image. Only CC0, public domain, CC BY and CC BY-SA
    images are kept (no NC/ND, GFDL-only, fair use or unknown terms) and every kept image carries its
    credit (author), license, license URL and the Commons file page as ``sourceUrl``.

Matching is conservative. Each university gets ``match.confidence``:
  high    the English label/alias equals the full name (or its stated former name), country matches,
          it is an educational institution, and no other candidate ties;
  medium  equal to a shortened form (campus/faculty suffix dropped) or a very close fuzzy match;
  low     plausible candidate only - reported for review, no data is taken from it;
  none    nothing found.
The seed script only uses high (and, if asked, medium) matches.

Nothing here touches our database or bucket. Responses are cached on disk (``--cache-dir``) so re-runs are free
and polite. All requests send a generic bot User-Agent, ``maxlag``, small concurrency and retry with backoff.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable

import httpx

from scripts.abroad.seed_source import DEFAULT_SOURCE, load_seed

USER_AGENT = "ProCounselBot/1.0 (+https://procounsel.co.in)"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"

COUNTRY_QID = {"usa": "Q30", "uk": "Q145", "australia": "Q408", "ireland": "Q27"}

# instance-of (P31) values that mean "a higher-education institution" (the description is also checked).
EDU_TYPES = {
    "Q3918", "Q875538", "Q902104", "Q15936437", "Q189004", "Q2418495", "Q38723", "Q1371037", "Q23002054",
    "Q62078547", "Q1188663", "Q5341295", "Q23002042", "Q3354859", "Q2385804", "Q4671277", "Q1664720",
    "Q847027", "Q7894959", "Q1321960", "Q6540832", "Q13226383", "Q2467461", "Q1543855", "Q1663017",
    "Q15911738", "Q3551775", "Q4057925", "Q20971972", "Q1059324", "Q19844914", "Q5155040", "Q1059478",
    "Q19820110", "Q3914", "Q2135465", "Q1244442", "Q11396180", "Q1365560", "Q273458", "Q1416012",
}
EDU_WORDS = re.compile(r"universit|college|institut|school|academy|conservatoire|polytechnic|seminary", re.I)
NOT_INSTITUTION = {"Q5", "Q4167410", "Q13406463", "Q11424", "Q215380", "Q476028", "Q847017", "Q41176", "Q13442814"}

# Place types for the "city" field: settlements are preferred; admin areas are skipped.
SETTLEMENT_TYPES = {
    "Q515", "Q1549591", "Q1093829", "Q3957", "Q532", "Q498162", "Q486972", "Q15127012", "Q1637706", "Q200250",
    "Q5119", "Q15284", "Q7930989", "Q62049", "Q188509", "Q211690", "Q1115575", "Q1187811", "Q123705",
    "Q4286337", "Q22865", "Q2264924", "Q1907114", "Q174844", "Q1080794", "Q3184121", "Q1394476", "Q15078955",
    "Q1758856", "Q14762300", "Q2177636", "Q1529096", "Q2989400",
}
ADMIN_TYPES = {
    "Q35657", "Q47168", "Q6256", "Q3624078", "Q3336843", "Q180673", "Q769603", "Q1136601", "Q15060255",
    "Q179872", "Q5852411", "Q48091", "Q349084", "Q1002812", "Q1187580", "Q1350310", "Q21272276",
    "Q13360155", "Q55237813",
}
COUNTRY_WORDS = {"usa": ["USA", "United States"], "uk": ["UK", "United Kingdom", "England", "London"],
                 "australia": ["Australia"], "ireland": ["Ireland"]}

IMAGE_PROPS = {"P18": "cover", "P8592": "gallery", "P3451": "gallery", "P5775": "gallery"}
EXTMETA = "LicenseShortName|License|LicenseUrl|Artist|Credit|AttributionRequired|Restrictions|UsageTerms|Copyrighted"
GALLERY_MAX = 8
CATEGORY_SKIP = re.compile(
    r"logo|seal|crest|coat[ _]of[ _]arms|\bmap\b|diagram|chart|floor[ _]?plan|\bflag\b|signature|portrait|"
    r"headshot|\bteam\b|athlet|football|basketball|baseball|soccer|hockey|lacrosse|volleyball|softball|"
    r"wrestl|cheerlead|mascot|player|coach|president|chancellor|dean|graduat|commencement|protest|"
    r"document|letter|certificate|diploma|yearbook|newspaper|poster|ticket|stamp|coin|medal|\bbook\b|"
    r"\bpage\b|scan|\.pdf|\.svg|\.tif|\.gif|screenshot|\bplaque\b",
    re.I,
)
DESCRIPTION_MAX = 1500


# ---------------------------------------------------------------- http (cached, polite)
class Http:
    def __init__(self, cache_dir: Path, concurrency: int) -> None:
        self.cache_dir = cache_dir
        self.client = httpx.Client(headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"},
                                   timeout=60, follow_redirects=True)
        self.sem = threading.Semaphore(concurrency)
        self.requests = 0
        self.cache_hits = 0
        self._lock = threading.Lock()

    def _cache_path(self, url: str, params: dict[str, Any]) -> Path:
        key = hashlib.sha1((url + "?" + json.dumps(params, sort_keys=True)).encode()).hexdigest()
        return self.cache_dir / key[:2] / f"{key}.json"

    def get_json(self, url: str, params: dict[str, Any]) -> Any:
        is_api = url.endswith("api.php")
        if is_api:
            params = {**params, "format": "json", "formatversion": "2", "maxlag": "5"}
        path = self._cache_path(url, params)
        if path.exists():
            with self._lock:
                self.cache_hits += 1
            return json.loads(path.read_text(encoding="utf-8"))
        headers = {"Accept": "application/sparql-results+json"} if not is_api else {}
        delay = 2.0
        for attempt in range(7):
            try:
                with self.sem:
                    with self._lock:
                        self.requests += 1
                    response = self.client.get(url, params=params, headers=headers)
                    time.sleep(0.15)  # keep each worker under ~6 req/s
            except httpx.TransportError as error:
                print(f"  network error ({error!r}), retrying", file=sys.stderr)
                time.sleep(delay)
                delay *= 2
                continue
            if response.status_code == 200:
                data = response.json()
                err = data.get("error") if isinstance(data, dict) else None
                if err and err.get("code") == "maxlag":
                    time.sleep(float(response.headers.get("Retry-After") or 5))
                    continue
                if err:
                    raise RuntimeError(f"{url}: API error {err}")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data), encoding="utf-8")
                return data
            if response.status_code in (429, 500, 502, 503, 504):
                wait = float(response.headers.get("Retry-After") or delay)
                print(f"  HTTP {response.status_code}, waiting {wait:.0f}s", file=sys.stderr)
                time.sleep(wait)
                delay = min(delay * 2, 60)
                continue
            response.raise_for_status()
        raise RuntimeError(f"{url}: gave up after retries")


def chunks(items: list[Any], size: int) -> Iterable[list[Any]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


# ---------------------------------------------------------------- names
def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ").replace("st.", "saint").replace("'", "")
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return re.sub(r"^the ", "", text)


def name_variants(name: str) -> tuple[list[str], list[str]]:
    """(full-name forms, shortened forms). Full forms name the same institution; shortened ones drop a suffix."""
    full: list[str] = []
    short: list[str] = []

    def add(bucket: list[str], value: str) -> None:
        value = re.sub(r"\s+", " ", value).strip(" ,-–—")
        if value and value not in full and value not in short:
            bucket.append(value)

    add(full, name)
    base = re.sub(r"\s*\([^)]*\)", "", name).strip()
    add(full, base)
    for inner in re.findall(r"\(([^)]*)\)", name):
        former = re.match(r"(?i)\s*(?:formerly|previously|was)\s+(.+)", inner)
        if former:
            add(full, former.group(1))
        elif " " in inner.strip() or len(inner.strip()) > 5:  # "MCPHS University", "SUNY New Paltz" (not bare acronyms)
            add(full, inner)
    add(full, re.sub(r"(?i)^the\s+", "", base))
    for sep in (" – ", " — ", " - ", ", "):
        if sep in base:
            add(full, base.replace(sep, " "))     # "Purdue University – Northwest" -> "Purdue University Northwest"
            add(short, base.split(sep)[0])        # "University of Redlands, Los Angeles" -> "University of Redlands"
    # Trailing city in the name ("Hult International Business School Boston"): try without the last word.
    words = base.split()
    if len(words) >= 4 and not re.search(r"(?i)universit|college|school|institute", words[-1]):
        add(short, " ".join(words[:-1]))
    return full, short


# ---------------------------------------------------------------- wikidata helpers
def claim_values(entity: dict[str, Any], prop: str) -> list[Any]:
    claims = entity.get("claims", {}).get(prop, [])
    good = [c for c in claims if c.get("rank") != "deprecated"]
    good.sort(key=lambda c: 0 if c.get("rank") == "preferred" else 1)
    out = []
    for claim in good:
        value = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
        if value is not None:
            out.append(value)
    return out


def qids(entity: dict[str, Any], prop: str) -> list[str]:
    return [v["id"] for v in claim_values(entity, prop) if isinstance(v, dict) and "id" in v]


def en_label(entity: dict[str, Any]) -> str:
    return (entity.get("labels", {}).get("en") or {}).get("value") or ""


def en_names(entity: dict[str, Any]) -> list[str]:
    names = [en_label(entity)] + [a.get("value", "") for a in entity.get("aliases", {}).get("en", [])]
    return [n for n in names if n]


def search_candidates(http: Http, uni: dict[str, Any]) -> list[str]:
    full, short = name_variants(uni["name"])
    found: list[str] = []
    for query in (full + short)[:6]:
        data = http.get_json(WIKIDATA_API, {"action": "wbsearchentities", "search": query, "language": "en",
                                            "type": "item", "limit": "7"})
        found += [row["id"] for row in data.get("search", [])]
    country = COUNTRY_QID[uni["country"]]
    base = re.sub(r"\s*\([^)]*\)", "", uni["name"]).strip()
    data = http.get_json(WIKIDATA_API, {"action": "query", "list": "search", "srlimit": "5", "srnamespace": "0",
                                        "srsearch": f"{base} haswbstatement:P17={country}"})
    found += [row["title"] for row in data.get("query", {}).get("search", [])]
    return list(dict.fromkeys(q for q in found if re.fullmatch(r"Q\d+", q)))


def fetch_entities(http: Http, ids: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for batch in chunks(sorted(ids), 40):
        data = http.get_json(WIKIDATA_API, {"action": "wbgetentities", "ids": "|".join(batch), "languages": "en",
                                            "props": "labels|aliases|descriptions|claims|sitelinks",
                                            "sitefilter": "enwiki"})
        out.update({k: v for k, v in data.get("entities", {}).items() if "missing" not in v})
    return out


def score_candidate(uni: dict[str, Any], entity: dict[str, Any]) -> tuple[int, str]:
    full, short = name_variants(uni["name"])
    full_n = {norm(v) for v in full}
    short_n = {norm(v) for v in short}
    names_n = {norm(n) for n in en_names(entity)}
    p31 = set(qids(entity, "P31"))
    description = (entity.get("descriptions", {}).get("en") or {}).get("value") or ""
    if p31 & NOT_INSTITUTION:
        return 0, "not an institution"
    countries = set(qids(entity, "P17"))
    country = COUNTRY_QID[uni["country"]]
    if countries and country not in countries:
        return 0, "different country"
    edu = bool(p31 & EDU_TYPES) or bool(EDU_WORDS.search(description)) or bool(EDU_WORDS.search(en_label(entity)))
    if not edu:
        return 0, "not an educational institution"
    # The label is the name plus the country or a listed campus ("University of Notre Dame Australia",
    # "Northeastern University London" for the UK entry whose campus is London).
    places = COUNTRY_WORDS[uni["country"]] + [c for c in uni.get("campuses", []) if len(c.split()) <= 3]
    suffixed = {norm(f"{v} {p}") for v in full for p in places}
    if names_n & full_n:
        score, reason = 100, "exact name"
    elif names_n & suffixed:
        score, reason = 92, "exact name plus country/campus"
    elif names_n & short_n:
        score, reason = 75, "exact match on shortened name"
    else:
        best = max((SequenceMatcher(None, a, b).ratio() for a in full_n for b in names_n), default=0.0)
        if best >= 0.93:
            score, reason = 70, f"close name ({best:.2f})"
        elif best >= 0.82:
            score, reason = 45, f"similar name ({best:.2f})"
        else:
            return 0, f"name differs ({best:.2f})"
    if not countries:
        score -= 20
        reason += ", no country on Wikidata"
    if claim_values(entity, "P576"):
        score -= 30
        reason += ", marked dissolved"
    if "enwiki" in entity.get("sitelinks", {}):
        score += 2
    return score, reason


def choose(uni: dict[str, Any], candidates: list[str], entities: dict[str, Any]) -> dict[str, Any]:
    scored = []
    for qid in candidates:
        entity = entities.get(qid)
        if entity:
            score, reason = score_candidate(uni, entity)
            if score > 0:
                scored.append((score, qid, reason))
    scored.sort(key=lambda row: (-row[0], int(row[1][1:])))
    if not scored:
        return {"qid": None, "confidence": "none", "score": 0, "reason": "no plausible Wikidata item",
                "alternatives": []}
    score, qid, reason = scored[0]
    alternatives = [{"qid": q, "label": en_label(entities[q]), "score": s, "reason": r} for s, q, r in scored[1:4]]
    if len(scored) > 1 and scored[1][0] >= 90 and score >= 90:
        score = min(score, 80)
        reason += f"; ambiguous with {scored[1][1]}"
    confidence = "high" if score >= 90 else "medium" if score >= 60 else "low"
    entity = entities[qid]
    return {
        "qid": qid, "label": en_label(entity),
        "description": (entity.get("descriptions", {}).get("en") or {}).get("value"),
        "confidence": confidence, "score": score, "reason": reason, "alternatives": alternatives,
        "url": f"https://www.wikidata.org/wiki/{qid}",
    }


# ---------------------------------------------------------------- places / extracts / images
def resolve_places(http: Http, place_ids: list[str]) -> dict[str, dict[str, Any]]:
    """QID -> {label, types} via one SPARQL query per chunk."""
    out: dict[str, dict[str, Any]] = {}
    for batch in chunks(sorted(set(place_ids)), 150):
        values = " ".join(f"wd:{q}" for q in batch)
        query = ("SELECT ?p ?l ?t WHERE { VALUES ?p { " + values + " } "
                 "OPTIONAL { ?p rdfs:label ?l FILTER(lang(?l) = 'en') } OPTIONAL { ?p wdt:P31 ?t } }")
        data = http.get_json(WIKIDATA_SPARQL, {"query": query, "format": "json"})
        for row in data.get("results", {}).get("bindings", []):
            qid = row["p"]["value"].rsplit("/", 1)[-1]
            place = out.setdefault(qid, {"label": None, "types": set()})
            if "l" in row:
                place["label"] = row["l"]["value"]
            if "t" in row:
                place["types"].add(row["t"]["value"].rsplit("/", 1)[-1])
    return out


def city_of(entity: dict[str, Any], places: dict[str, dict[str, Any]]) -> str | None:
    options = qids(entity, "P159") + qids(entity, "P131")
    fallback = None
    for qid in options:
        place = places.get(qid)
        if not place or not place["label"]:
            continue
        label = place["label"]
        if re.match(r"(?i)(london borough of|royal borough of|city of london|city of westminster)", label):
            return "London"
        label = re.sub(r"(?i)^city of ", "", label)
        label = re.sub(r",.*$", "", label)
        if place["types"] & SETTLEMENT_TYPES:
            return label
        if fallback is None and not place["types"] & ADMIN_TYPES:
            fallback = label
    return fallback


def year_of(entity: dict[str, Any]) -> int | None:
    for value in claim_values(entity, "P571"):
        match = re.match(r"^[+]?(\d{3,4})-", str(value.get("time", "")) if isinstance(value, dict) else "")
        if match and 1000 <= int(match.group(1)) <= datetime.now().year:
            return int(match.group(1))
    return None


def website_of(entity: dict[str, Any]) -> str | None:
    for value in claim_values(entity, "P856"):
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value
    return None


def fetch_extracts(http: Http, titles: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for batch in chunks(sorted(set(titles)), 20):
        data = http.get_json(WIKIPEDIA_API, {"action": "query", "prop": "extracts", "exintro": "1",
                                             "explaintext": "1", "exlimit": "20", "redirects": "1",
                                             "titles": "|".join(batch)})
        query = data.get("query", {})
        alias = {row["to"]: row["from"] for key in ("normalized", "redirects") for row in query.get(key, [])}
        for page in query.get("pages", []):
            text = page.get("extract")
            if not text:
                continue
            title = page["title"]
            while title in alias:
                title = alias[title]
            out[title] = text
    return out


def trim_description(text: str) -> str:
    text = re.sub(r"\s*\([^()]*(?:pronounced|listen|Irish:|Welsh:|Scottish Gaelic:|IPA)[^()]*\)", "", text)
    text = re.sub(r"\s+\n", "\n", text).strip()
    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    out = ""
    for paragraph in paragraphs:
        candidate = f"{out}\n\n{paragraph}" if out else paragraph
        if len(candidate) > DESCRIPTION_MAX:
            if not out:  # one long paragraph: cut at a sentence end
                cut = paragraph[:DESCRIPTION_MAX]
                out = cut[: cut.rfind(". ") + 1] or cut
            break
        out = candidate
    return out


def clean_html(value: Any, limit: int = 200) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rstrip()


def license_of(meta: dict[str, Any]) -> tuple[str | None, str]:
    """(accepted license name, reason). Only CC0 / public domain / CC BY / CC BY-SA."""
    short = str(meta.get("LicenseShortName", {}).get("value") or "")
    code = str(meta.get("License", {}).get("value") or "")
    text = f"{short} {code}".lower()
    if re.search(r"\bnc\b|\bnd\b|-nc|-nd|non-?commercial|no ?deriv|fair use|non-free", text):
        return None, f"restricted license ({short or code})"
    if re.search(r"cc0|public domain|\bpd\b|^pd|pd-", text):
        return (short or "Public domain"), "ok"
    if re.search(r"cc[- ]by(?:[- ]sa)?[- ]\d", text):
        return short or code.upper(), "ok"
    return None, f"license not allowed ({short or code or 'unknown'})"


def image_infos(http: Http, files: list[str], width: int) -> dict[str, dict[str, Any]]:
    """File name (as in Wikidata, without "File:") -> imageinfo page (or {"missing": True})."""
    out: dict[str, dict[str, Any]] = {}
    for batch in chunks(sorted(set(files)), 40):
        data = http.get_json(COMMONS_API, {"action": "query", "prop": "imageinfo", "iiurlwidth": str(width),
                                           "iiprop": "url|size|mime|extmetadata", "iiextmetadatafilter": EXTMETA,
                                           "titles": "|".join(f"File:{name}" for name in batch)})
        query = data.get("query", {})
        alias = {row["to"]: row["from"] for row in query.get("normalized", [])}
        for page in query.get("pages", []):
            title = alias.get(page["title"], page["title"])
            out[title.removeprefix("File:")] = page
    return out


def candidate_from(page: dict[str, Any], role: str, origin: str) -> tuple[dict[str, Any] | None, str]:
    if page.get("missing") or not page.get("imageinfo"):
        return None, "file missing on Commons"
    info = page["imageinfo"][0]
    meta = info.get("extmetadata") or {}
    license_name, reason = license_of(meta)
    if not license_name:
        return None, reason
    credit = clean_html(meta.get("Artist", {}).get("value")) or clean_html(meta.get("Credit", {}).get("value"))
    public_domain = bool(re.search(r"cc0|public domain|\bpd\b", license_name.lower()))
    if not credit:
        if not public_domain:
            return None, "no author credit"
        credit = "Unknown author (public domain), via Wikimedia Commons"
    restrictions = clean_html(meta.get("Restrictions", {}).get("value"), 120) or None
    return {
        "role": role, "origin": origin, "file": page["title"],
        "url": info.get("url"), "thumbUrl": info.get("thumburl") or info.get("url"),
        "width": info.get("width"), "height": info.get("height"), "mime": info.get("mime"),
        "license": license_name, "licenseUrl": clean_html(meta.get("LicenseUrl", {}).get("value"), 300) or None,
        "credit": credit, "sourceUrl": info.get("descriptionurl"), "restrictions": restrictions,
    }, "ok"


def photo_ok(candidate: dict[str, Any], min_width: int = 1000) -> str | None:
    """Reason to skip a gallery/cover photo, or None if it looks like a usable landscape photo."""
    width, height = candidate.get("width") or 0, candidate.get("height") or 0
    if candidate.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
        return f"not a photo ({candidate.get('mime')})"
    if width < min_width or height < min_width * 0.55:
        return f"too small ({width}x{height})"
    if not 1.2 <= width / max(height, 1) <= 2.4:
        return f"not landscape ({width}x{height})"
    return None


CAMPUS_WORDS = re.compile(r"campus|hall|building|library|quad|tower|aerial|view|entrance|gate|square|cent(?:re|er)|"
                          r"court|chapel|lawn|green|house|college|universit|school|lecture|theatre|union", re.I)
ARCHIVAL = re.compile(r"\bNARA\b|\b1[0-8]\d\d\b|\b19[0-7]\d\b|museum|\bzoo\b|visit|exhibit|tureen|bones|\bclass\b|"
                      r"regiment|detachment|interior of|painting|engraving|drawing|lithograph|postcard", re.I)


def category_score(title: str, category: str) -> int:
    """Rough "is this a present-day campus photo" score from the file name; <= 0 means skip."""
    if ARCHIVAL.search(title):
        return 0
    score = 1
    if CAMPUS_WORDS.search(title):
        score += 2
    tokens = {t for t in norm(category).split() if len(t) > 3 and t not in {"university", "college", "school"}}
    if tokens & set(norm(title).split()):
        score += 2
    return score


def category_gallery(http: Http, category: str) -> list[dict[str, Any]]:
    data = http.get_json(COMMONS_API, {"action": "query", "generator": "categorymembers",
                                       "gcmtitle": f"Category:{category}", "gcmtype": "file", "gcmlimit": "40",
                                       "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
                                       "iiurlwidth": "1600", "iiextmetadatafilter": EXTMETA})
    out = []
    for page in data.get("query", {}).get("pages", []):
        if CATEGORY_SKIP.search(page.get("title", "")):
            continue
        score = category_score(page.get("title", ""), category)
        if score <= 0:
            continue
        candidate, _ = candidate_from(page, "gallery", "commons-category")
        if candidate and not photo_ok(candidate, 1200):
            out.append({**candidate, "needsReview": True, "rankScore": score})
    out.sort(key=lambda c: (-c["rankScore"], -(c["width"] * c["height"])))
    return out


# ---------------------------------------------------------------- main
def collect(seed: list[dict[str, Any]], http: Http, workers: int, with_category: bool) -> dict[str, Any]:
    print(f"[1/6] searching Wikidata for {len(seed)} universities", file=sys.stderr)
    with ThreadPoolExecutor(workers) as pool:
        candidates = dict(zip([u["slug"] for u in seed], pool.map(lambda u: search_candidates(http, u), seed)))
    all_ids = sorted({q for ids in candidates.values() for q in ids})
    print(f"[2/6] fetching {len(all_ids)} candidate items", file=sys.stderr)
    entities = fetch_entities(http, all_ids)

    matches = {u["slug"]: choose(u, candidates[u["slug"]], entities) for u in seed}
    usable = {slug: entities[m["qid"]] for slug, m in matches.items() if m["confidence"] in ("high", "medium")}
    # Low matches keep their candidate for review but nothing else is collected for them.

    print("[3/6] resolving cities", file=sys.stderr)
    place_ids = [q for e in usable.values() for q in qids(e, "P159") + qids(e, "P131")]
    places = resolve_places(http, place_ids) if place_ids else {}

    print("[4/6] fetching Wikipedia lead sections", file=sys.stderr)
    titles = {slug: e["sitelinks"]["enwiki"]["title"] for slug, e in usable.items() if "enwiki" in e.get("sitelinks", {})}
    extracts = fetch_extracts(http, list(titles.values()))

    print("[5/6] fetching Commons image metadata", file=sys.stderr)
    photo_files = [str(v) for e in usable.values() for p in IMAGE_PROPS for v in claim_values(e, p)]
    logo_files = [str(v) for e in usable.values() for v in claim_values(e, "P154")]
    photo_info = image_infos(http, photo_files, 1600)
    logo_info = image_infos(http, logo_files, 512)

    categories: dict[str, list[dict[str, Any]]] = {}
    if with_category:
        print("[6/6] scanning Commons categories for gallery photos", file=sys.stderr)
        jobs = {slug: str(claim_values(e, "P373")[0]) for slug, e in usable.items() if claim_values(e, "P373")}
        with ThreadPoolExecutor(workers) as pool:
            categories = dict(zip(jobs, pool.map(lambda c: category_gallery(http, c), jobs.values())))

    rows: dict[str, Any] = {}
    for uni in seed:
        slug = uni["slug"]
        match = matches[slug]
        row: dict[str, Any] = {"slug": slug, "name": uni["name"], "country": uni["country"], "match": match,
                               "fields": {}, "images": {"cover": None, "logo": None, "gallery": [], "rejected": []},
                               "review": match["confidence"] != "high"}
        entity = usable.get(slug)
        if entity is None:
            rows[slug] = row
            continue
        title = titles.get(slug)
        description = trim_description(extracts.get(title, "")) if title else ""
        coords = next((v for v in claim_values(entity, "P625") if isinstance(v, dict)), None)
        row["fields"] = {
            "website": website_of(entity),
            "founded": year_of(entity),
            "city": city_of(entity, places),
            "description": description or None,
            "descriptionSource": {
                "name": "Wikipedia", "license": "CC BY-SA 4.0",
                "licenseUrl": "https://creativecommons.org/licenses/by-sa/4.0/",
                "url": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"),
            } if description and title else None,
            "coordinates": {"lat": coords["latitude"], "lng": coords["longitude"]} if coords else None,
            "commonsCategory": (claim_values(entity, "P373") or [None])[0],
        }
        images = row["images"]
        seen: set[str] = set()
        for prop, role in IMAGE_PROPS.items():
            for name in claim_values(entity, prop):
                page = photo_info.get(str(name))
                if page is None:
                    continue
                candidate, reason = candidate_from(page, role, f"wikidata:{prop}")
                problem = photo_ok(candidate, 960) if candidate and role == "cover" else None
                if candidate and candidate["mime"] not in ("image/jpeg", "image/png", "image/webp"):
                    problem = f"not a photo ({candidate['mime']})"
                if not candidate or problem:
                    images["rejected"].append({"file": page.get("title"), "origin": prop, "reason": problem or reason})
                    continue
                if candidate["file"] in seen:
                    continue
                seen.add(candidate["file"])
                if role == "cover" and images["cover"] is None:
                    images["cover"] = candidate
                elif len(images["gallery"]) < GALLERY_MAX:
                    images["gallery"].append({**candidate, "role": "gallery"})
        for candidate in categories.get(slug, []):
            if candidate["file"] not in seen and len(images["gallery"]) < GALLERY_MAX:
                seen.add(candidate["file"])
                images["gallery"].append(candidate)
        curated = [g for g in images["gallery"] if g["origin"].startswith("wikidata:") and not photo_ok(g, 960)]
        if images["cover"] is None and curated:
            # No usable P18: use a curated Wikidata photo (aerial / night view) instead. Category photos are
            # never promoted to cover automatically - they need a human look first.
            images["gallery"].remove(curated[0])
            images["cover"] = {**curated[0], "role": "cover", "fallback": True}
        for name in claim_values(entity, "P154"):
            page = logo_info.get(str(name))
            if page is None:
                continue
            candidate, reason = candidate_from(page, "logo", "wikidata:P154")
            if candidate:
                images["logo"] = candidate
                break
            images["rejected"].append({"file": page.get("title"), "origin": "P154", "reason": reason})
        rows[slug] = row
    return rows


def coverage(rows: dict[str, Any]) -> dict[str, Any]:
    def count(pred: Any) -> int:
        return sum(1 for r in rows.values() if pred(r))

    confident = lambda r: r["match"]["confidence"] in ("high", "medium")  # noqa: E731
    by_country: dict[str, dict[str, int]] = {}
    for r in rows.values():
        c = by_country.setdefault(r["country"], {"total": 0, "high": 0, "medium": 0, "cover": 0})
        c["total"] += 1
        c["high"] += r["match"]["confidence"] == "high"
        c["medium"] += r["match"]["confidence"] == "medium"
        c["cover"] += r["images"]["cover"] is not None
    return {
        "total": len(rows),
        "confidence": {k: count(lambda r, k=k: r["match"]["confidence"] == k) for k in ("high", "medium", "low", "none")},
        "confidentMatch": count(confident),
        "cover": count(lambda r: r["images"]["cover"] is not None),
        "coverFromP18": count(lambda r: (r["images"]["cover"] or {}).get("origin") == "wikidata:P18"),
        "coverOnHigh": count(lambda r: r["images"]["cover"] is not None and r["match"]["confidence"] == "high"),
        "logo": count(lambda r: r["images"]["logo"] is not None),
        "galleryCurated1plus": count(lambda r: any(not g.get("needsReview") for g in r["images"]["gallery"])),
        "gallery1plus": count(lambda r: len(r["images"]["gallery"]) >= 1),
        "gallery3plus": count(lambda r: len(r["images"]["gallery"]) >= 3),
        "description": count(lambda r: bool(r["fields"].get("description"))),
        "website": count(lambda r: bool(r["fields"].get("website"))),
        "city": count(lambda r: bool(r["fields"].get("city"))),
        "founded": count(lambda r: bool(r["fields"].get("founded"))),
        "byCountry": by_country,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="Website abroadUniversities.ts")
    parser.add_argument("--cache-dir", type=Path, default=Path(tempfile.gettempdir()) / "abroad-cache")
    parser.add_argument("--out", type=Path, required=True, help="manifest JSON to write (keep it outside the repo)")
    parser.add_argument("--only", help="comma-separated slugs")
    parser.add_argument("--workers", type=int, default=3, help="parallel requests (keep small)")
    parser.add_argument("--no-category", action="store_true", help="skip Commons category gallery photos")
    args = parser.parse_args()

    seed = load_seed(args.source)
    if args.only:
        wanted = set(args.only.split(","))
        seed = [u for u in seed if u["slug"] in wanted]
    http = Http(args.cache_dir, max(1, min(args.workers, 4)))
    rows = collect(seed, http, max(1, min(args.workers, 4)), not args.no_category)
    stats = coverage(rows)
    manifest = {
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": str(args.source), "userAgent": USER_AGENT,
        "coverage": stats, "universities": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(stats, indent=1))
    print(f"requests: {http.requests}, cache hits: {http.cache_hits}; manifest: {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
