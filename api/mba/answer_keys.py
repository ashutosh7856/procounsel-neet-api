"""Answer keys for the public answer-key pages: ``GET /answer-keys/{key_id}`` (contract: docs/mba-api.md →
"Answer keys").

The website shows the questions to everyone, but the answers and worked solutions only after a free login, so
they must never ship in the website's code or prerendered HTML (both repositories are public). They live here
instead, in ``mbaAnswerKeys/{key_id}``:

    { exam: "CAT", updated: "2026-12-07", answers: { "<questionId>": { answer: str, solution: str } } }

written by ``scripts/mba/seed_answer_key.py`` from a JSON file kept outside git. Any logged-in account may read
a key (the website's login gate accepts every role); without a valid login JWT the route answers 401.

Answer-key pages get traffic spikes (CAT result day), so a key is cached in memory for ``CACHE_SECONDS``.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel

from api.auth import CurrentUser, get_current_user
from api.db import SafeFirestore, get_db
from api.db.firebase import DB_TIMEOUT

router = APIRouter()

COLLECTION = "mbaAnswerKeys"
KEY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
QUESTION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$")
MAX_TEXT = 4000
CACHE_SECONDS = 300

_cache: dict[str, tuple[float, "AnswerKey"]] = {}
_lock = threading.Lock()


class KeyAnswer(BaseModel):
    answer: str
    solution: str


class AnswerKey(BaseModel):
    id: str
    exam: str
    updated: str | None
    answers: dict[str, KeyAnswer]


def _text(value: Any) -> str | None:
    return value.strip()[:MAX_TEXT] if isinstance(value, str) and value.strip() else None


def parse_answer_key(key_id: str, raw: dict[str, Any]) -> AnswerKey:
    """Whitelisted view of a stored key: only well-formed question ids with both an answer and a solution."""
    answers: dict[str, KeyAnswer] = {}
    stored = raw.get("answers")
    for qid, item in (stored.items() if isinstance(stored, dict) else ()):
        if not (isinstance(qid, str) and QUESTION_ID_RE.match(qid) and isinstance(item, dict)):
            continue
        answer, solution = _text(item.get("answer")), _text(item.get("solution"))
        if answer and solution:
            answers[qid] = KeyAnswer(answer=answer, solution=solution)
    return AnswerKey(id=key_id, exam=_text(raw.get("exam")) or "", updated=_text(raw.get("updated")), answers=answers)


def clear_cache() -> None:
    with _lock:
        _cache.clear()


@router.get("/answer-keys/{key_id}", response_model=AnswerKey)
def get_answer_key(
    key_id: str,
    response: Response,
    _user: CurrentUser = Depends(get_current_user),
    db: SafeFirestore = Depends(get_db),
) -> AnswerKey:
    """🔒 Any logged-in account. The answers and solutions of a public answer-key page, by question id."""
    if not KEY_ID_RE.match(key_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such answer key.")
    response.headers["Cache-Control"] = "private, no-store"
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key_id)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    snap = db.collection(COLLECTION).document(key_id).get(timeout=DB_TIMEOUT)
    if not snap.exists:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such answer key.")
    key = parse_answer_key(key_id, snap.to_dict() or {})
    with _lock:
        _cache[key_id] = (now, key)
    return key
