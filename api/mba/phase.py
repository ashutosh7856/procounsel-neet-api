"""Where a student is in the MBA admission season, derived from their data (no manual toggle).

The exam date is the profile's ``examDate`` (any MBA exam the student set), else the official CAT date
(``data/mba/exams/cat.json``). Before it the student is ``preparing``; on it, ``exam_day``. After it the phase
follows the student's own records — the CAT result in the profile and the admission outcomes on the shortlist
(applications.py):

* ``interviews``  a WAT / GD / PI call with no interview done and no result yet
* ``decisions``   otherwise, an interview done or a result (admit / waitlist / reject) recorded
* ``calls``       otherwise, the CAT result entered or a call recorded
* ``awaiting_result`` otherwise

Only this season's records count: a CAT result whose ``year`` is older than the season's CAT, and shortlist
outcomes last dated before the season began (1 July of that CAT's year), are a past attempt's and are ignored.

Result information is given only for the official CAT date, and only as the bulletin states it (``keyDates``
"Result" entry: text + tentative flag) — never as an invented day.

Pure functions (no I/O, no clock) so every phase is unit-tested; dashboard.py, planner.py and
notifications.py call them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

Phase = Literal["preparing", "exam_day", "awaiting_result", "calls", "interviews", "decisions"]
PHASES: tuple[str, ...] = ("preparing", "exam_day", "awaiting_result", "calls", "interviews", "decisions")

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


def cat_season_year(day: date) -> int:
    """The CAT year of the admission season an exam date belongs to. CAT is written in November or December;
    the exams of January to June (XAT, CMAT, MAH-CET, ...) belong to the previous year's CAT season."""
    return day.year if day.month >= 7 else day.year - 1


def season_start(timeline: ExamTimeline) -> date:
    return date(cat_season_year(timeline.exam_date), 7, 1)


def current_cat_result(profile: dict[str, Any] | None, timeline: ExamTimeline | None) -> dict[str, Any] | None:
    """The profile's CAT result, unless it is marked as an earlier CAT than this season's (a retake).
    A result with no year (entered by an older client) is taken as current."""
    cat = (profile or {}).get("catResult")
    if not isinstance(cat, dict):
        return None
    year = cat.get("year")
    if timeline is not None and isinstance(year, int) and year < cat_season_year(timeline.exam_date):
        return None
    return cat


def exam_timeline(profile: dict[str, Any] | None, official: date | None = None) -> ExamTimeline | None:
    """The student's own exam date if set, else the official CAT date."""
    official = official if official is not None else official_cat_date()
    own = _day((profile or {}).get("examDate"))
    if own:
        return ExamTimeline(own, "profile", own == official)
    if official:
        return ExamTimeline(official, "official", True)
    return None


@dataclass(frozen=True)
class AppState:
    """One shortlisted institute's admission progress, from its ``outcome`` (and the entry's own status)."""

    slug: str
    name: str
    applied: bool = False
    called: bool = False  # WAT / GD / PI call
    interview_date: date | None = None
    interview_done: bool = False
    result: str | None = None  # admit | waitlist | reject
    decision: str | None = None  # accepted | declined
    last_activity: date | None = None  # latest date on the outcome (marks, interview date; else when it was saved)
    updated_at: datetime | None = None  # when the outcome was last saved

    @property
    def interview_pending(self) -> bool:
        return self.called and not self.interview_done and self.result is None


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def app_state(slug: str, name: str, outcome: dict[str, Any], status: str | None = None) -> AppState:
    """From applications._outcome(entry). The shortlist status the student picked ("interview", "offer") counts too."""
    call = outcome.get("shortlisted") or None
    result = (outcome.get("result") or {}).get("value")
    if result is None and status == "offer":
        result = "admit"
    updated_at = _moment(outcome.get("updatedAt"))
    days = [d for d in (_day((outcome.get(k) or {}).get("date")) for k in ("applied", "shortlisted", "interviewDone",
                                                                          "result", "decision")) if d]
    interview = _day((call or {}).get("interviewDate"))
    if interview:
        days.append(interview)
    if not days and updated_at:
        days.append(updated_at.date())
    return AppState(
        slug=slug, name=name,
        applied=outcome.get("applied") is not None or status in ("applied", "interview", "offer"),
        called=call is not None or status in ("interview", "offer"),
        interview_date=interview,
        interview_done=outcome.get("interviewDone") is not None,
        result=result,
        decision=(outcome.get("decision") or {}).get("value"),
        last_activity=max(days) if days else None,
        updated_at=updated_at,
    )


def season_apps(timeline: ExamTimeline | None, apps: tuple[AppState, ...] | list[AppState]) -> list[AppState]:
    """The outcomes of this season: drops those last dated before it began (a previous attempt's). Undated ones stay."""
    if timeline is None:
        return list(apps)
    start = season_start(timeline)
    return [a for a in apps if a.last_activity is None or a.last_activity >= start]


def derive_phase(today: date, timeline: ExamTimeline | None, has_result: bool = False,
                 apps: tuple[AppState, ...] | list[AppState] = ()) -> Phase:
    if timeline is not None and today < timeline.exam_date:
        return "preparing"
    if timeline is not None and today == timeline.exam_date:
        return "exam_day"
    apps = season_apps(timeline, apps)
    if any(a.interview_pending for a in apps):
        return "interviews"
    if any(a.interview_done or a.result for a in apps):
        return "decisions"
    if has_result or any(a.called for a in apps):
        return "calls"
    return "awaiting_result" if timeline is not None else "preparing"


def upcoming_interviews(today: date, apps: tuple[AppState, ...] | list[AppState]) -> list[AppState]:
    """Pending interviews with a date today or later, soonest first."""
    return sorted((a for a in apps if a.interview_pending and a.interview_date and a.interview_date >= today),
                  key=lambda a: (a.interview_date, a.name))


def interviews_to_mark(today: date, apps: tuple[AppState, ...] | list[AppState]) -> list[AppState]:
    """Pending interviews whose date has passed (not yet marked done or given a result), most recent first."""
    return sorted((a for a in apps if a.interview_pending and a.interview_date and a.interview_date < today),
                  key=lambda a: (a.interview_date, a.name), reverse=True)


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
