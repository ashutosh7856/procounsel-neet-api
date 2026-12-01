"""Where a student is in the MBA admission season, derived from their data (no manual toggle).

The exam date is the profile's ``examDate`` (any MBA exam the student set), else the official CAT date
(``data/mba/exams/cat.json``). Before it the student is ``preparing``; on it, ``exam_day``; after it,
``awaiting_result``. Result information is given only for the official CAT date, and only as the bulletin
states it (``keyDates`` "Result" entry: text + tentative flag) — never as an invented day.

Pure functions (no I/O, no clock) so every phase is unit-tested; dashboard.py, planner.py and
notifications.py call them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

Phase = Literal["preparing", "exam_day", "awaiting_result"]
PHASES: tuple[str, ...] = ("preparing", "exam_day", "awaiting_result")

ROOT = Path(__file__).resolve().parents[2]


def _day(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@lru_cache(maxsize=1)
def _cat_data() -> dict[str, Any]:
    try:
        data = json.loads((ROOT / "data" / "mba" / "exams" / "cat.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def official_cat_date() -> date | None:
    """The CAT exam date (``keyDates`` entry for the exam itself)."""
    for entry in _cat_data().get("keyDates") or []:
        if not isinstance(entry, dict):
            continue
        event = str(entry.get("event") or "").lower()
        if "exam" in event and "registration" not in event and "admit" not in event:
            found = _day(entry.get("date"))
            if found:
                return found
    return None


def official_cat_result() -> dict[str, Any] | None:
    """The bulletin's result line, verbatim: ``{expectedText, tentative, sourceTitle, sourceUrl}``."""
    data = _cat_data()
    entry = next((e for e in data.get("keyDates") or [] if isinstance(e, dict)
                  and str(e.get("event") or "").strip().lower() == "result"), None)
    if entry is None:
        return None
    text = entry.get("dateText") if isinstance(entry.get("dateText"), str) else entry.get("date")
    if not isinstance(text, str) or not text.strip():
        return None
    bulletin = next((s for s in data.get("sources") or [] if isinstance(s, dict)
                     and "bulletin" in str(s.get("title") or "").lower()), None) or {}
    return {
        "expectedText": text.strip(),
        "tentative": entry.get("tentative") is not False,
        "sourceTitle": bulletin.get("title") if isinstance(bulletin.get("title"), str) else None,
        "sourceUrl": bulletin.get("url") if isinstance(bulletin.get("url"), str) and bulletin["url"].startswith("https://") else None,
    }


@dataclass(frozen=True)
class ExamTimeline:
    exam_date: date
    source: Literal["profile", "official"]
    is_official_cat: bool  # the date is this cycle's CAT date, so CAT's result line applies

    @property
    def label(self) -> str:
        return "CAT" if self.is_official_cat else "your exam"


def exam_timeline(profile: dict[str, Any] | None, official: date | None = None) -> ExamTimeline | None:
    """The student's own exam date if set, else the official CAT date."""
    official = official if official is not None else official_cat_date()
    own = _day((profile or {}).get("examDate"))
    if own:
        return ExamTimeline(own, "profile", own == official)
    if official:
        return ExamTimeline(official, "official", True)
    return None


def derive_phase(today: date, timeline: ExamTimeline | None) -> Phase:
    if timeline is None or today < timeline.exam_date:
        return "preparing"
    if today == timeline.exam_date:
        return "exam_day"
    return "awaiting_result"


def days_to_exam(today: date, timeline: ExamTimeline | None) -> int | None:
    """Days left (0 on exam day); ``None`` once the exam is over or with no date."""
    if timeline is None or today > timeline.exam_date:
        return None
    return (timeline.exam_date - today).days


def days_since_exam(today: date, timeline: ExamTimeline | None) -> int | None:
    if timeline is None or today <= timeline.exam_date:
        return None
    return (today - timeline.exam_date).days


def result_info(timeline: ExamTimeline | None, declared: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """CAT result line for the official CAT date, with ``declared`` once an official result update is published."""
    if timeline is None or not timeline.is_official_cat:
        return None
    line = official_cat_result()
    if line is None:
        return None
    return {**line, "declared": declared is not None,
            "declaredSourceUrl": (declared or {}).get("sourceUrl") or None}
