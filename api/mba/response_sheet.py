"""CAT score from the official response sheet: ``POST /cat/response-sheet-score`` (public).

A CAT candidate's response sheet (linked from iimcat.ac.in) is an HTML page on the exam
vendor's CDN (``cdn.digialm.com``). For every question it carries the official provisional
answer key and the candidate's own response:

* MCQ ("Question Type: MCQ"): the correct option has class ``rightAns`` (the others
  ``wrngAns``); the candidate's choice is "Chosen Option: 1-4" or "--" when not answered.
* TITA ("Question Type: SA"): "Possible Answer: 4231" in the ``rightAns`` cell, with an
  "Answer Type" (Equal, or a range) and "Case Sensitivity"; the candidate's entry is
  "Given Answer: ..." or "--".

The sheet is fetched server-side (it sends no CORS headers), only from ``*.digialm.com`` and
never through a redirect to another host, read once and discarded: nothing is stored or
logged. Only the question panels are parsed; the candidate panel (name, application number,
test centre) is never read or returned.

Marking (official CAT scheme): +3 for a correct answer, -1 for a wrong MCQ, 0 for a wrong
TITA or an unanswered question. A question whose key is missing (dropped) is reported and
not scored. The score is the raw score under the provisional key; the IIMs normalise across
slots before percentiles, and the final key can change after objections.
"""

from __future__ import annotations

import html as htmllib
import re
import urllib.error
import urllib.request
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter()

MARK_CORRECT = 3
MARK_MCQ_WRONG = -1
MARK_TITA_WRONG = 0

ALLOWED_HOST_SUFFIX = ".digialm.com"
MAX_BYTES = 6_000_000
TIMEOUT_SECONDS = 20
SECTION_ORDER = ("VARC", "DILR", "QA")

Status = Literal["correct", "wrong", "unattempted", "no_key"]


# --- URL checks -------------------------------------------------------------------------


def _allowed_host(host: str | None) -> bool:
    host = (host or "").lower().rstrip(".")
    return host == ALLOWED_HOST_SUFFIX[1:] or host.endswith(ALLOWED_HOST_SUFFIX)


def clean_sheet_url(raw: str) -> str:
    """The https URL to fetch, or ValueError with a reason the student can act on."""
    url = (raw or "").strip()
    if not url:
        raise ValueError("Paste the link to your CAT response sheet.")
    if re.search(r"\s", url):
        raise ValueError("The link has spaces in it. Copy it again from the address bar of your response sheet.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("Paste the full link, starting with https://")
    if not _allowed_host(parts.hostname):
        raise ValueError(
            "This is not a CAT response sheet link. Open your response sheet from iimcat.ac.in and copy the link "
            "of that page (it starts with https://cdn.digialm.com/)."
        )
    if parts.username or parts.password or (parts.port not in (None, 443, 80)):
        raise ValueError("This is not a CAT response sheet link.")
    # Drop the "#..." fragment; always use https.
    return urlunsplit(("https", parts.hostname, parts.path, parts.query, ""))


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib hook
        if not _allowed_host(urlsplit(newurl).hostname) or urlsplit(newurl).scheme != "https":
            raise urllib.error.HTTPError(newurl, code, "redirect to another host refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_sheet(url: str) -> str:
    opener = urllib.request.build_opener(_SameHostRedirects)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; ProCounsel score calculator)"})
    with opener.open(req, timeout=TIMEOUT_SECONDS) as resp:  # noqa: S310 - host allow-listed above
        body = resp.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("This page is too large to be a CAT response sheet.")
    return body.decode("utf-8", errors="replace")


# --- Parsing ----------------------------------------------------------------------------


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _menu_value(block: str, label: str) -> str | None:
    m = re.search(rf"{re.escape(label)}\s*:\s*</td>\s*<td[^>]*>(.*?)</td>", block, re.S)
    return _text(m.group(1)) if m else None


def _blank(value: str | None) -> bool:
    return value is None or value.strip() in ("", "--", "-", "—")


class SheetQuestion(BaseModel):
    number: int = Field(description="Position in the section, from 1.")
    section: str
    type: Literal["MCQ", "TITA"]
    questionId: str | None = None
    response: str | None = Field(None, description="Chosen option (MCQ) or typed answer (TITA); null when not answered.")
    key: str | None = Field(None, description="Correct option(s) or accepted answer(s), as on the sheet.")
    status: Status
    marks: int


def _option_numbers(block: str, cls: str) -> list[str]:
    nums = []
    for m in re.finditer(rf'<td[^>]*class="{cls}"[^>]*>\s*(?:<img[^>]*>\s*)?(\d+)\s*\.', block):
        nums.append(m.group(1))
    return nums


def _tita_matches(given: str, possible: str, answer_type: str, case_sensitive: bool) -> bool:
    g = given.strip()
    if not case_sensitive:
        g = g.lower()
    raw = possible.strip() if case_sensitive else possible.strip().lower()
    range_m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(?:to|-|–)\s*(-?\d+(?:\.\d+)?)", raw)
    if answer_type.lower().startswith("range") or range_m:
        if not range_m:
            return False
        try:
            lo, hi, val = float(range_m.group(1)), float(range_m.group(2)), float(g)
        except ValueError:
            return False
        return min(lo, hi) <= val <= max(lo, hi)
    for option in re.split(r"\s*(?:,|;|\bor\b)\s*", raw):
        if not option:
            continue
        if g.replace(" ", "") == option.replace(" ", ""):
            return True
        try:
            if float(g) == float(option):
                return True
        except ValueError:
            pass
    return False


def parse_sheet(page: str) -> list[SheetQuestion]:
    """Every question on the sheet, in section order. Raises ValueError if it is not a CAT sheet."""
    starts = [(m.start(), _text(m.group(1))) for m in re.finditer(r'<div class="section-lbl"[^>]*>(.*?)</div>', page, re.S)]
    if not starts:
        raise ValueError("This page has no CAT sections. Check that you copied the link of your response sheet.")
    questions: list[SheetQuestion] = []
    for i, (start, label) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(page)
        name = re.sub(r"^Section\s*:\s*", "", label, flags=re.I).strip().upper()
        section = next((s for s in SECTION_ORDER if name.startswith(s)), name)
        for n, block in enumerate(re.split(r'<div class="question-pnl"', page[start:end])[1:], start=1):
            qtype_raw = (_menu_value(block, "Question Type") or "").upper()
            qid = _menu_value(block, "Question ID")
            if qtype_raw == "MCQ":
                chosen = _menu_value(block, "Chosen Option")
                keys = _option_numbers(block, "rightAns")
                response = None if _blank(chosen) else chosen.strip()
                if not keys:
                    status: Status = "no_key"
                elif response is None:
                    status = "unattempted"
                else:
                    status = "correct" if response in keys else "wrong"
                marks = {"correct": MARK_CORRECT, "wrong": MARK_MCQ_WRONG}.get(status, 0)
                questions.append(SheetQuestion(number=n, section=section, type="MCQ", questionId=qid,
                                               response=response, key=", ".join(keys) or None, status=status, marks=marks))
            elif qtype_raw in ("SA", "TITA"):
                given_m = re.search(r"Given Answer\s*:\s*</td>\s*<td[^>]*>(.*?)</td>", block, re.S)
                given = _text(given_m.group(1)) if given_m else None
                key_m = re.search(r'class="rightAns"[^>]*>\s*Possible Answer\s*:?\s*(.*?)</td>', block, re.S)
                key = _text(key_m.group(1)) if key_m else None
                type_m = re.search(r"Answer Type\s*:\s*([A-Za-z ]+)", block)
                case_m = re.search(r"Case Sensitivity\s*:\s*(Yes|No)", block, re.I)
                response = None if _blank(given) else given.strip()
                if not key:
                    status = "no_key"
                elif response is None:
                    status = "unattempted"
                else:
                    ok = _tita_matches(response, key, type_m.group(1) if type_m else "Equal",
                                       bool(case_m and case_m.group(1).lower() == "yes"))
                    status = "correct" if ok else "wrong"
                marks = MARK_CORRECT if status == "correct" else (MARK_TITA_WRONG if status == "wrong" else 0)
                questions.append(SheetQuestion(number=n, section=section, type="TITA", questionId=qid,
                                               response=response, key=key, status=status, marks=marks))
    if not questions:
        raise ValueError("No questions found on this page. Check that you copied the link of your response sheet.")
    return questions


# --- Scoring ----------------------------------------------------------------------------


class TypeCounts(BaseModel):
    correct: int = 0
    wrong: int = 0
    unattempted: int = 0


class SectionScore(BaseModel):
    id: str
    questions: int
    attempted: int
    correct: int
    wrong: int
    unattempted: int
    noKey: int
    mcq: TypeCounts
    tita: TypeCounts
    score: int
    maxScore: int


class SheetScore(BaseModel):
    sections: list[SectionScore]
    total: SectionScore
    questions: list[SheetQuestion]
    marking: dict[str, int]
    notes: list[str]


def _tally(section_id: str, qs: list[SheetQuestion]) -> SectionScore:
    mcq, tita = TypeCounts(), TypeCounts()
    for q in qs:
        bucket = mcq if q.type == "MCQ" else tita
        if q.status in ("correct", "wrong", "unattempted"):
            setattr(bucket, q.status, getattr(bucket, q.status) + 1)
    correct = mcq.correct + tita.correct
    wrong = mcq.wrong + tita.wrong
    unattempted = mcq.unattempted + tita.unattempted
    no_key = sum(1 for q in qs if q.status == "no_key")
    return SectionScore(
        id=section_id, questions=len(qs), attempted=correct + wrong, correct=correct, wrong=wrong,
        unattempted=unattempted, noKey=no_key, mcq=mcq, tita=tita,
        score=sum(q.marks for q in qs), maxScore=MARK_CORRECT * (len(qs) - no_key),
    )


def score_sheet(questions: list[SheetQuestion]) -> SheetScore:
    order = [s for s in SECTION_ORDER if any(q.section == s for q in questions)]
    order += sorted({q.section for q in questions} - set(order))
    sections = [_tally(s, [q for q in questions if q.section == s]) for s in order]
    total = _tally("TOTAL", questions)
    notes = []
    if total.noKey:
        notes.append(f"{total.noKey} question(s) have no answer key on the sheet (possibly dropped) and are not scored.")
    if [s for s in SECTION_ORDER if s not in order]:
        notes.append("Some CAT sections were not found on this sheet; check that it is the full response sheet.")
    return SheetScore(
        sections=sections, total=total, questions=questions,
        marking={"correct": MARK_CORRECT, "mcqWrong": MARK_MCQ_WRONG, "titaWrong": MARK_TITA_WRONG},
        notes=notes,
    )


# --- Endpoint ---------------------------------------------------------------------------


class SheetRequest(BaseModel):
    url: str = Field(max_length=2048)


@router.post("/cat/response-sheet-score", response_model=SheetScore)
def response_sheet_score(body: SheetRequest) -> SheetScore:
    try:
        url = clean_sheet_url(body.url)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    try:
        page = fetch_sheet(url)
    except urllib.error.HTTPError as e:
        detail = (
            "This response sheet link has expired or is wrong. Open your response sheet again from iimcat.ac.in and copy the new link."
            if e.code in (403, 404, 410)
            else "The response sheet could not be opened right now. Try again in a minute."
        )
        raise HTTPException(status_code=422 if e.code in (403, 404, 410) else 502, detail=detail) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(status_code=502, detail="The response sheet could not be opened right now. Try again in a minute.") from None
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    try:
        return score_sheet(parse_sheet(page))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
