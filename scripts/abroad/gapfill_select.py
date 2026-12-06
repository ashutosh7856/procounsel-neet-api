"""Pure selection rules for ``gapfill.py`` (no network, no database): which medium Wikidata matches to trust,
which Commons-category photo becomes a cover, which official-website image becomes a logo, and which live
fields may be filled. Kept free of I/O so tests can pin every rule down.
"""

from __future__ import annotations

import math
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

from scripts.abroad.collect_images import ARCHIVAL, COUNTRY_WORDS, EDU_WORDS, name_variants, norm

# ---------------------------------------------------------------- shared helpers
# Words that say nothing about *which* institution or place a phrase names.
FILLER = {
    "university", "universities", "college", "institute", "polytechnic", "academy", "school", "of", "the", "and",
    "at", "for", "in", "de", "a", "an", "on", "with", "from", "to", "by", "s",
    # faculties / divisions
    "business", "law", "medicine", "medical", "engineering", "art", "arts", "science", "sciences", "music",
    "nursing", "management", "graduate", "education", "health", "design", "technology", "studies", "research",
    "professional", "continuing", "extension", "division", "faculty", "department", "centre", "center",
    # photo / building words
    "aerial", "view", "views", "main", "building", "buildings", "campus", "entrance", "gate", "gates", "hall",
    "library", "north", "south", "east", "west", "old", "new", "front", "photo", "panorama", "night", "tower",
    "house", "quad", "quadrangle", "city", "central", "upper", "lower", "park", "square", "street", "road",
    "lawn", "green", "chapel", "court", "student", "students", "union", "residence", "residences", "village",
}
SUBUNIT = re.compile(r"(?i)\b(school|college|faculty|division|extension|department|programs?|professional|"
                     r"continuing|institute of|graduate)\b")
US_STATES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
    "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
    "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
    "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    "new south wales", "victoria", "queensland", "south australia", "western australia", "tasmania",
}


def tokens(text: str | None) -> set[str]:
    return set(norm(text or "").split())


def distinctive(text: str | None) -> set[str]:
    return {t for t in tokens(text) if t not in FILLER and len(t) > 1}


def same_name(a: str, b: str) -> bool:
    """Equal after normalising (also treats "St" and "Saint" as the same word)."""
    fix = lambda s: re.sub(r"\bsaint\b", "st", norm(s))  # noqa: E731
    return fix(a) == fix(b)


def is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        return not str(value.get("url") or "").strip()
    if isinstance(value, (list, tuple)):
        return len(value) == 0
    return False


# ---------------------------------------------------------------- medium matches
STATION = r"(?:rail|railway|power|tram|bus|train|weather|radio) station|station (?:in|at|of)"
BAD_ENTITY = re.compile(rf"(?i)residential college|community|census|{STATION}|club|tram stop|bus stop|marker|"
                        r"building|university system|college system|education organization|suburb|campus of")
SUB_ENTITY = re.compile(rf"(?i)campus|branch|residential college|former|school of|college of|business school|"
                        rf"{STATION}|community|census|club|building|marker|stop|suburb")


def _segments(name: str) -> list[tuple[str, bool]]:
    """(segment, in parentheses) parts of a name split at parentheses, commas and dashes."""
    parts = [(p.strip(), True) for p in re.findall(r"\(([^)]*)\)", name)]
    base = re.sub(r"\s*\([^)]*\)", "", name)
    parts += [(p.strip(), False) for p in re.split(r"\s+[–—-]\s+|,\s*", base)]
    return [(p, paren) for p, paren in parts if p]


def extra_segments(name: str, label: str) -> list[tuple[str, bool]]:
    """Parts of our name that the Wikidata label does not contain ("Flint" in "University of Michigan – Flint",
    "Boston" in "Hult International Business School Boston")."""
    label_n = norm(label)
    label_words = label_n.split()
    extra = []
    for segment, paren in _segments(name):
        seg_n = norm(segment)
        if not seg_n or seg_n in label_n:
            continue
        if label_n and label_n in seg_n:  # the segment is the label plus something: keep only the something
            leftover = " ".join(t for t in seg_n.split() if t not in label_words)
            if leftover:
                extra.append((leftover, paren))
            continue
        extra.append((segment, paren))
    return extra


def review_medium(name: str, country: str, match: dict[str, Any], city: str | None,
                  alt: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Decide whether a medium-confidence Wikidata match is clearly the same institution.

    ``alt`` = {"label", "description"} of the candidate it was ambiguous with (if any).
    Returns (accept, reason). Anything doubtful is rejected.
    """
    label = match.get("label") or ""
    description = match.get("description") or ""
    reason = match.get("reason") or ""
    if not match.get("qid") or not label:
        return False, "no Wikidata item"
    if "no country" in reason:
        return False, "Wikidata item has no country"
    if not EDU_WORDS.search(description) or BAD_ENTITY.search(description):
        return False, f"item is not clearly this university ({description or 'no description'})"
    if alt and same_name(alt.get("label") or "", name):
        alt_desc = alt.get("description") or ""
        if EDU_WORDS.search(alt_desc) and not SUB_ENTITY.search(alt_desc):
            return False, f"another institution has the same name ({alt.get('label')}: {alt_desc})"
    if reason.startswith("close name"):
        return (True, "same name (St/Saint spelling)") if same_name(name, label) else (False, f"name differs: {label}")
    city_tokens = tokens(city)
    notes = []
    for segment, paren in extra_segments(name, label):
        seg_n = norm(segment)
        if seg_n in {norm(w) for w in COUNTRY_WORDS.get(country, [])} or seg_n in US_STATES:
            notes.append(f"{segment}: country/state")
            continue
        if paren and re.fullmatch(r"[A-Z&]{2,8}(?:\s+[A-Z&]{2,8}){0,2}", segment.strip()):
            notes.append(f"{segment}: acronym")
            continue
        sub = SUBUNIT.search(segment)
        if sub:
            prefix = segment[: sub.start()].strip()
            # "(Gabelli School of Business)", "Daniel's College of Business", "– College of Engineering":
            # a school inside the university. "Irvine Division of ..." (a place before the unit) is not trusted.
            if paren or not prefix or re.search(r"[’']s$", prefix) or tokens(prefix) <= tokens(label) | city_tokens:
                notes.append(f"{segment}: school/division of it")
                continue
            return False, f"names another campus or unit: {segment}"
        if seg_n and set(seg_n.split()) <= city_tokens:
            notes.append(f"{segment}: its city")
            continue
        return False, f"names another campus/city ({segment}; Wikidata city {city or 'unknown'})"
    return True, "same institution" + (f" ({'; '.join(notes)})" if notes else "")


# ---------------------------------------------------------------- covers from Commons-category photos
PEOPLE_EVENTS = re.compile(
    r"(?i)\b(speaking|speech|speaker|lecture by|talk by|portrait|people|person|students?|crowd|ceremony|"
    r"graduation|commencement|convocation|conference|meeting|summit|protest|rally|concert|festival|parade|"
    r"performance|visits?|visiting|award|dinner|party|selfie|interview|reception|meetup|wikimania|edit-?a-?thon|"
    r"hackathon|workshop|alumni|staff|team|players?|vs\.?|with professor|queen|king|prince|princess|minister|"
    r"president|chancellor|mayor|senator|governor|bishop|forum|election|debate|association|society|launch|"
    r"opening|celebration|vigil|strike|occupation|demonstration|expo|open day|orientation|seminar|symposium|"
    r"panel|session|photoshoot|wedding|signing)\b")
INTERIOR = re.compile(
    r"(?i)\b(interior|inside|indoors?|lobby|foyer|atrium|classroom|lecture (?:hall|theatre|theater|room)|"
    r"laborator(?:y|ies)|lab|labs|auditorium|corridor|hallway|staircase|stairwell|stairs|room|office|cafeteria|"
    r"canteen|dining hall|reading room|exhibit|exhibition|display|ceiling|organ|stained glass|window)\b")
OBJECTS = re.compile(
    r"(?i)\b(maps?|logo|seal|crest|coat of arms|emblem|sign|signage|plaque|statue|sculpture|bust|memorial|"
    r"monument|grave|tomb|document|letter|certificate|diploma|book|poster|banner|flags?|stamp|coin|medal|"
    r"painting|drawing|engraving|lithograph|postcard|illustration|diagram|plan|chart|screenshot|bench|bikes?|"
    r"bicycles?|cars?|bus|buses|tram|train|citirider|demolition|construction|wellcome|fire|flood)\b")
SPORTS = re.compile(
    r"(?i)\b(stadium|arena|field ?house|gymnasium|gym|ballpark|football|soccer|basketball|baseball|softball|"
    r"rugby|cricket|hockey|lacrosse|tennis|athletics|swimming|pool|track and field|boathouse|rowing|"
    r"sports? (?:centre|center|complex|hall|ground|field)s?)\b")
BAD_CATEGORY = re.compile(
    r"(?i)people|events|speakers|interiors?|sports|athletic|stadiums|statues|sculptures|maps|logos|portraits|"
    r"conferences|meetings|graduation|commencement|students|alumni|faculty and staff|teams|vehicles|buses|"
    r"history of|wikimania|demolition|construction")
EXTERIOR = re.compile(
    r"(?i)\b(campus|exterior|fa[cç]ade|aerial|drone|panorama|panoramic|buildings?|hall|quad(?:rangle)?|tower|"
    r"entrance|gate(?:way|s)?|lawn|chapel|library|cent(?:re|er)|house|courtyard|plaza|square|view)\b")
STRONG_EXTERIOR = re.compile(r"(?i)\b(campus|exterior|fa[cç]ade|aerial|drone|panorama|panoramic|quad(?:rangle)?)\b")
GOOD_CATEGORY = re.compile(r"(?i)buildings|campus|aerial|exterior|architecture|quad")

INST_WORD = r"(?:University|College|Institute|Polytechnic|Academy)"
CAP = r"[A-Z][\w'’&.\-]*"
INST_MENTION = re.compile(rf"((?:{CAP}\s+){{1,5}}{INST_WORD}(?:\s+(?:of|for)\s+(?:the\s+)?{CAP}(?:\s+{CAP}){{0,3}})?"
                          rf"|{INST_WORD}\s+of\s+(?:the\s+)?{CAP}(?:,?\s+{CAP}){{0,3}})")
NAMED_CAMPUS = re.compile(r"\b((?:[A-Z][a-z]+[ -]){0,2}[A-Z][a-z]+)\s+[Cc]ampus\b")


def photo_text(candidate: dict[str, Any]) -> str:
    title = str(candidate.get("file") or "").removeprefix("File:").rsplit(".", 1)[0].replace("_", " ")
    return " ".join(x for x in (title, candidate.get("description"), candidate.get("objectName")) if x)


def other_institution(text: str, own: set[str]) -> str | None:
    """An institution named in the text that is not ours (``own`` = our distinctive name tokens)."""
    for mention in INST_MENTION.findall(text):
        words = distinctive(mention)
        if words and not words <= own:
            return mention.strip()
    return None


def other_campus(text: str, own: set[str], city: str | None, campuses: list[str]) -> str | None:
    """A campus or campus town named in the text that is not ours (satellite campus / other city)."""
    allowed = own | tokens(city)
    for name in NAMED_CAMPUS.findall(text):
        words = distinctive(name)
        if words and not words <= allowed:
            return f"{name} campus"
    for place in campuses or []:
        if city and same_name(place, city):
            continue
        if place and re.search(rf"(?i)\b{re.escape(place)}\b", text) and not tokens(place) <= allowed:
            return place
    return None


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371 * 2 * math.asin(min(1.0, math.sqrt(h)))


def subject_problem(candidate: dict[str, Any]) -> str | None:
    """Text-only check (title/description): people, events, interiors, objects/signs/maps, sports, archival."""
    text = photo_text(candidate)
    for label, pattern in (("people/event", PEOPLE_EVENTS), ("interior", INTERIOR), ("object/map/logo", OBJECTS),
                           ("sports", SPORTS)):
        hit = pattern.search(text)
        if hit:
            return f"{label}: {hit.group(0)!r}"
    if ARCHIVAL.search(text):
        return "archival/historic image"
    stem = photo_text({"file": candidate.get("file")}).strip()
    if re.search(r"(?i)(sign|logo|seal|map|crest)\s*\d*$", stem):  # "UofOsign", "CUlogo2"
        return f"object/map/logo: {stem!r}"
    return None


def cover_problem(candidate: dict[str, Any], ctx: dict[str, Any]) -> str | None:
    """Why a Commons photo must not be a cover, or None.

    ``ctx``: {"own": distinctive name tokens, "city", "campuses", "coords": (lat, lng) | None}.
    """
    width, height = candidate.get("width") or 0, candidate.get("height") or 0
    if candidate.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
        return f"not a photo ({candidate.get('mime')})"
    if width < 1200 or not 1.2 <= width / max(height, 1) <= 2.4:
        return f"not a landscape photo >=1200px ({width}x{height})"
    if not candidate.get("license") or not candidate.get("credit") or not candidate.get("sourceUrl"):
        return "missing licence or attribution"
    text = photo_text(candidate)
    subject = subject_problem(candidate)
    if subject:
        return subject
    year = re.match(r"\s*(\d{4})", str(candidate.get("dateTaken") or ""))
    if year and int(year.group(1)) < 1995:
        return f"old photo ({year.group(1)})"
    bad_cat = next((c for c in candidate.get("categories") or [] if BAD_CATEGORY.search(c)), None)
    if bad_cat:
        return f"category: {bad_cat}"
    other = other_institution(text, ctx.get("own") or set())
    if other:
        return f"names another institution: {other}"
    campus = other_campus(text, ctx.get("own") or set(), ctx.get("city"), ctx.get("campuses") or [])
    if campus:
        return f"names another campus/city: {campus}"
    geo, coords = candidate.get("geo"), ctx.get("coords")
    if geo and coords and distance_km(tuple(geo), tuple(coords)) > 15:
        return f"taken {distance_km(tuple(geo), tuple(coords)):.0f} km from the university"
    if not EXTERIOR.search(text) and not any(GOOD_CATEGORY.search(c) for c in candidate.get("categories") or []):
        return "nothing says it shows the campus or a building"
    return None


def cover_score(candidate: dict[str, Any], ctx: dict[str, Any]) -> int:
    text = photo_text(candidate)
    title = photo_text({"file": candidate.get("file")})
    score = 0
    score += 3 if EXTERIOR.search(title) else 2 if EXTERIOR.search(text) else 0
    score += 2 if STRONG_EXTERIOR.search(text) else 0
    score += 1 if any(GOOD_CATEGORY.search(c) for c in candidate.get("categories") or []) else 0
    score += 1 if distinctive(title) & (ctx.get("own") or set()) else 0
    width, height = candidate.get("width") or 0, candidate.get("height") or 1
    score += 1 if width >= 2000 else 0
    score += 1 if 1.3 <= width / height <= 1.9 else 0
    geo, coords = candidate.get("geo"), ctx.get("coords")
    score += 1 if geo and coords and distance_km(tuple(geo), tuple(coords)) <= 3 else 0
    return score


def pick_cover(candidates: list[dict[str, Any]], ctx: dict[str, Any], min_score: int = 4
               ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Best acceptable cover and the list of (file, reason) rejections."""
    rejected, ok = [], []
    for candidate in candidates:
        problem = cover_problem(candidate, ctx)
        if problem:
            rejected.append({"file": candidate.get("file"), "reason": problem})
            continue
        score = cover_score(candidate, ctx)
        if score < min_score:
            rejected.append({"file": candidate.get("file"), "reason": f"weak evidence (score {score})"})
            continue
        ok.append((score, (candidate.get("width") or 0) * (candidate.get("height") or 0), candidate))
    if not ok:
        return None, rejected
    ok.sort(key=lambda row: (-row[0], -row[1]))
    return {**ok[0][2], "score": ok[0][0]}, rejected


# ---------------------------------------------------------------- logos from the official website
GENERIC_LOGO_URL = re.compile(
    r"(?i)wp-includes|wordpress|w-logo|squarespace|wix(?:static)?\.|weebly|shopify|hubspot|hs-fs|"
    r"druplicon|/core/misc/|/misc/favicon|godaddy|cloudflare|cookielaw|onetrust|google|gstatic|facebook|"
    r"twitter|linkedin|instagram|youtube|apple-pay|paypal|default[-_]?(?:logo|favicon)|placeholder|"
    r"site-icon-default|blank\.|spacer\.|pixel\.")
HEADERISH = re.compile(r"(?i)header|masthead|brand|navbar|site-logo|logo")
PRIORITY = {"apple-touch-icon": 0, "icon": 1, "apple-touch-icon-default": 2, "header-img": 3, "og:logo": 4}


def _sizes(value: str | None) -> int:
    best = 0
    for w, h in re.findall(r"(\d+)\s*[xX]\s*(\d+)", value or ""):
        best = max(best, min(int(w), int(h)))
    return best


class _LogoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[dict[str, Any]] = []
        self.header_depth = 0
        self.stack: list[bool] = []
        self.imgs = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "link":
            rel = a.get("rel", "").lower()
            href = a.get("href", "").strip()
            if not href:
                return
            if "apple-touch-icon" in rel:
                self.found.append({"kind": "apple-touch-icon", "href": href, "size": _sizes(a.get("sizes")) or 180})
            elif re.search(r"\bicon\b", rel) and "mask-icon" not in rel:
                size = _sizes(a.get("sizes"))
                svg = a.get("type", "").endswith("svg") or href.lower().split("?")[0].endswith(".svg")
                if size >= 96 or svg:
                    self.found.append({"kind": "icon", "href": href, "size": size or 512})
            return
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key in ("og:logo", "logo") and a.get("content"):
                self.found.append({"kind": "og:logo", "href": a["content"].strip(), "size": 0})
            return
        if tag in ("img", "image", "source", "br", "hr", "input", "meta", "link"):
            if tag == "img":
                self.imgs += 1
                src = (a.get("src") or a.get("data-src") or "").strip()
                if not src and a.get("srcset"):
                    src = a["srcset"].split(",")[-1].strip().split(" ")[0]
                hint = " ".join(a.get(k, "") for k in ("class", "id", "alt", "src"))
                # A logo-named <img> in the page header (or among the first few images).
                if src and "logo" in hint.lower() and (self.header_depth > 0 or self.imgs <= 5):
                    self.found.append({"kind": "header-img", "href": src, "size": 0, "alt": a.get("alt", "")})
            return
        headerish = tag == "header" or bool(HEADERISH.search(" ".join((a.get("class", ""), a.get("id", "")))))
        self.stack.append(headerish)
        if headerish:
            self.header_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("img", "image", "source", "br", "hr", "input", "meta", "link") or not self.stack:
            return
        if self.stack.pop():
            self.header_depth -= 1


def logo_candidates(page_html: str, base_url: str) -> list[dict[str, Any]]:
    """Logo candidates found in a homepage, best first, as absolute URLs (generic/CMS icons removed)."""
    parser = _LogoParser()
    try:
        parser.feed(page_html)
    except Exception:  # noqa: BLE001 - broken markup: use what was parsed
        pass
    out, seen = [], set()
    for row in parser.found:
        url = urljoin(base_url, row["href"])
        if not url.startswith(("http://", "https://")) or url in seen or GENERIC_LOGO_URL.search(url):
            continue
        seen.add(url)
        out.append({**row, "url": url})
    out.sort(key=lambda r: (PRIORITY[r["kind"]], -r["size"]))
    host = urlparse(base_url)
    default = f"{host.scheme}://{host.netloc}/apple-touch-icon.png"
    if default not in seen and not any(r["kind"] == "apple-touch-icon" for r in out):
        out.append({"kind": "apple-touch-icon-default", "href": "/apple-touch-icon.png", "size": 180, "url": default})
        out.sort(key=lambda r: (PRIORITY[r["kind"]], -r["size"]))
    return out


def logo_problem(width: int, height: int, *, colors: int | None = None, url: str = "") -> str | None:
    """Why a downloaded logo image is not usable, or None. ``colors`` = distinct colours (None = unknown)."""
    if GENERIC_LOGO_URL.search(url or ""):
        return "generic CMS/hosting icon"
    if width <= 0 or height <= 0:
        return "no size"
    ratio = width / height
    if ratio < 0.75:
        return f"too tall ({width}x{height})"
    if ratio > 6:
        return f"too wide ({width}x{height})"
    if ratio <= 1.34 and min(width, height) < 96:
        return f"too small ({width}x{height}, need >=96px)"
    if ratio > 1.34 and (width < 192 or height < 40):
        return f"too small for a wide logo ({width}x{height})"
    if colors is not None and colors < 2:
        return "blank image"
    return None


def trademark_license(name: str) -> str:
    text = f"Trademark of {name}, shown for identification"
    return text if len(text) <= 80 else "Trademark of the university, shown for identification"


def website_logo_image(name: str, image_url: str, page_url: str, width: int, height: int) -> dict[str, Any]:
    return {"url": image_url, "source": "other", "credit": f"© {name}"[:200], "license": trademark_license(name),
            "sourceUrl": page_url, "width": width, "height": height}


# ---------------------------------------------------------------- applying to live documents
PATCH_FIELDS = ("coverImage", "logo", "description")


def fields_to_fill(live: dict[str, Any] | None, patch: dict[str, Any]) -> dict[str, Any]:
    """Subset of ``patch`` that may be written: only coverImage / logo / description (+ its source), only where
    the live document has the field empty and the field is not in ``adminEdited``."""
    if not live:
        return {}
    locked = {f for f in live.get("adminEdited") or [] if isinstance(f, str)}
    out: dict[str, Any] = {}
    for field in PATCH_FIELDS:
        value = patch.get(field)
        if is_empty(value) or field in locked or not is_empty(live.get(field)):
            continue
        out[field] = value
        if field == "description" and patch.get("descriptionSource") and "descriptionSource" not in locked:
            out["descriptionSource"] = patch["descriptionSource"]
    return out


def name_tokens(name: str, label: str | None = None) -> set[str]:
    full, short = name_variants(name)
    own: set[str] = set()
    for value in full + short + ([label] if label else []):
        own |= distinctive(value)
    return own


# ---------------------------------------------------------------- other free sources (Openverse, Commons search)
OPENVERSE_LICENSES = {"cc0": "CC0 1.0", "pdm": "Public Domain Mark 1.0", "by": "CC BY", "by-sa": "CC BY-SA"}
FILETYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def openverse_candidate(result: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Openverse image result -> cover candidate (same shape as Commons candidates), or (None, reason).
    Only CC0 / PDM / CC BY / CC BY-SA; non-public-domain images need a creator for the credit."""
    code = str(result.get("license") or "").lower()
    if code not in OPENVERSE_LICENSES:
        return None, f"license not allowed ({code or 'unknown'})"
    if result.get("mature"):
        return None, "marked mature"
    version = str(result.get("license_version") or "").strip()
    license_name = OPENVERSE_LICENSES[code] if code in ("cc0", "pdm") else f"{OPENVERSE_LICENSES[code]} {version}".strip()
    credit = re.sub(r"\s+", " ", str(result.get("creator") or "")).strip()[:200]
    if not credit:
        if code not in ("cc0", "pdm"):
            return None, "no creator credit"
        credit = "Unknown author (public domain)"
    page, url = result.get("foreign_landing_url"), result.get("url")
    if not page or not url or not str(url).startswith("https://"):
        return None, "no https image URL or source page"
    filetype = str(result.get("filetype") or "").lower() or str(url).split("?")[0].rsplit(".", 1)[-1].lower()
    provider = str(result.get("provider") or result.get("source") or "unknown")
    tags = [t.get("name") for t in result.get("tags") or [] if isinstance(t, dict) and t.get("name")]
    big, preview = url, result.get("thumbnail")
    if provider == "wikimedia":  # serve Commons thumbnails instead of the (often huge) original
        big, preview = commons_thumb(url, 1920) or url, commons_thumb(url, 330) or preview
    return {
        "role": "cover", "origin": f"openverse:{provider}", "file": str(result.get("title") or ""),
        "url": url, "thumbUrl": big, "preview": preview,
        "width": result.get("width"), "height": result.get("height"), "mime": FILETYPES.get(filetype, filetype),
        "license": license_name, "licenseUrl": result.get("license_url"), "credit": credit, "sourceUrl": page,
        "description": " ".join(tags)[:400] or None, "categories": tags,
        "imageSource": "wikimedia" if provider == "wikimedia" else "other",
    }, "ok"


def commons_thumb(url: str, width: int) -> str | None:
    """https://upload.wikimedia.org/wikipedia/commons/a/ab/F.jpg -> .../commons/thumb/a/ab/F.jpg/{width}px-F.jpg"""
    m = re.match(r"^(https://upload\.wikimedia\.org/wikipedia/commons)/([0-9a-f]/[0-9a-f]{2})/([^/?#]+)", url or "")
    if not m or m.group(3).lower().endswith((".svg", ".tif", ".tiff", ".pdf")):
        return None
    return f"{m.group(1)}/thumb/{m.group(2)}/{m.group(3)}/{width}px-{m.group(3)}"


def names_university(candidate: dict[str, Any], names: list[str]) -> bool:
    """The photo's title/tags/description contain one of the university's names (full or known short name)."""
    text = norm(" ".join([photo_text(candidate)] + list(candidate.get("categories") or [])))
    padded = f" {text} "
    return any(len(n) >= 6 and f" {n} " in padded for n in {norm(v) for v in names if v})


def stored_image(candidate: dict[str, Any]) -> dict[str, Any]:
    """Candidate from Openverse / Commons search -> stored Image (re-hosted by ``apply --write``)."""
    image = {
        "url": candidate.get("thumbUrl") or candidate["url"], "source": candidate.get("imageSource") or "wikimedia",
        "credit": candidate["credit"], "license": candidate["license"], "licenseUrl": candidate.get("licenseUrl"),
        "sourceUrl": candidate["sourceUrl"], "width": candidate.get("width"), "height": candidate.get("height"),
    }
    if image["licenseUrl"] and not str(image["licenseUrl"]).startswith("https://"):
        image["licenseUrl"] = "https://" + str(image["licenseUrl"]).split("://", 1)[-1]
    return {k: v for k, v in image.items() if v is not None}
