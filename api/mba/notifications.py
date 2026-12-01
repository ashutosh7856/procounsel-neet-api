"""In-app notifications, computed on request from the student's real state (no cron, nothing queued).

Read state lives in ``mbaNotificationState/{userId}``: ``{ userId, lastSeenAt, dismissed: [ids], updatedAt }``.
An item is unread when its ``at`` is after ``lastSeenAt`` (and it is not dismissed). Ids are stable for
as long as the condition lasts (day-scoped items get a new id each India-time day).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from api.auth import CurrentUser
from api.db import SafeFirestore, get_db

from . import phase as season
from .attempts import user_attempts
from .community import student_notifications as doubt_notifications
from .counsellor_requests import student_notifications as counsellor_notifications
from .dashboard import application_states
from .deps import student
from .exam_updates import cat_result_update
from .exam_updates import student_notifications as exam_update_notifications
from .planner import _week_tasks, parse_day, week_start_of
from .profile import load_profile
from .shortlist import known_institutes
from .stats import is_due
from .support import student_notifications as ticket_notifications
from .store import IST, get_bank, get_doc, iso, local_date, occ_update, parse_iso, user_stats, utcnow

router = APIRouter()

STATE = "mbaNotificationState"
SHORTLISTS = "mbaShortlists"
MILESTONES = (30, 14, 7, 1)
DEADLINE_WINDOW_DAYS = 7
NEW_MOCK_WINDOW_DAYS = 14
POST_EXAM_WINDOW_DAYS = 45  # the one "exam done" note stays listed this long (or until the result is declared)
MAX_DISMISSED = 200

Kind = Literal["plan_today", "plan_overdue", "mistakes_due", "resume_mock", "cat_countdown", "shortlist_deadline", "new_mock",
               "counsellor_update", "doubt_reply", "support_reply", "exam_update", "exam_done", "result_entry",
               "interview_upcoming"]
INTERVIEW_WINDOW_DAYS = 7


class Notification(BaseModel):
    id: str
    kind: Kind
    title: str
    detail: str
    href: str
    at: str
    unread: bool


class NotificationsResponse(BaseModel):
    items: list[Notification]
    unreadCount: int
    lastSeenAt: str | None


class SeenInput(BaseModel):
    model_config = {"extra": "forbid"}
    dismissIds: list[str] = Field(default_factory=list, max_length=50)


class SeenResponse(BaseModel):
    lastSeenAt: str
    dismissed: int


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=IST)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _countdown(exam: date, today: date, source: str | None, label: str = "CAT") -> dict[str, Any] | None:
    days_left = (exam - today).days
    if days_left < 0:
        return None
    if days_left == 0:
        return {"id": f"cat-{exam.isoformat()}-0", "kind": "cat_countdown", "title": f"{label[0].upper()}{label[1:]} is today",
                "detail": "All the best. Read every question fully and keep an eye on the section timer.",
                "href": "/mba/dashboard", "at": _day_start(exam)}
    milestone = next((m for m in sorted(MILESTONES) if days_left <= m), None)
    if milestone is None:
        return None
    whose = "" if source == "profile" else " (official date)"
    return {"id": f"cat-{exam.isoformat()}-{milestone}", "kind": "cat_countdown",
            "title": f"{_plural(days_left, 'day')} to {label}",
            "detail": f"{label[0].upper()}{label[1:]} is on {exam.strftime('%d %b %Y')}{whose}. Your study plan paces the mocks for the final weeks.",
            "href": "/mba/planner", "at": _day_start(exam - timedelta(days=milestone))}


def _exam_done(timeline: season.ExamTimeline, today: date, result: dict[str, Any] | None) -> dict[str, Any] | None:
    """One note the day after the exam (stable id, so it is read once): what happens next. No daily repeats."""
    exam = timeline.exam_date
    since = (today - exam).days
    if since < 1 or since > POST_EXAM_WINDOW_DAYS or (result and result["declared"]):
        return None
    if result:
        expected = result["expectedText"][0].lower() + result["expectedText"][1:]
        title = f"{timeline.label} done. Results: {expected}"
        detail = "Tentative, as the official bulletin says. Meanwhile your study plan has switched to interview prep."
    else:
        title = f"Exam done on {exam.strftime('%d %b')}"
        detail = "Your study plan has switched to interview prep: WAT, PI practice and AI mock interviews."
    return {"id": f"exam-done-{exam.isoformat()}", "kind": "exam_done", "title": title, "detail": detail,
            "href": "/mba/dashboard", "at": _day_start(exam + timedelta(days=1))}


def _result_entry(timeline: season.ExamTimeline, result: dict[str, Any] | None, profile: dict[str, Any] | None,
                  declared_at: datetime | None) -> dict[str, Any] | None:
    """Once the CAT result is officially out: one nudge to enter it, gone as soon as it is entered."""
    if not result or not result["declared"] or season.current_cat_result(profile, timeline) is not None:
        return None  # a result from an earlier CAT (a retake) does not count: ask for this one
    return {"id": f"cat-result-entry-{timeline.exam_date.isoformat()}", "kind": "result_entry",
            "title": "CAT results are out: add your percentile",
            "detail": "Enter it once. Colleges, interview prep and your counsellor use it from then on.",
            "href": "/mba/dashboard#cat-result", "at": declared_at or _day_start(timeline.exam_date + timedelta(days=1))}


def _interviews(apps: list[season.AppState], today: date) -> list[dict[str, Any]]:
    """One note per upcoming interview in the next week, raised again the day before and on the day.

    Each stage has its own id (so it is unread again even if the week's note was read or dismissed), and its time is
    when the stage began or, if later, when the date was saved: a date added after the bell was last opened is new.
    """
    items = []
    for app in season.upcoming_interviews(today, apps):
        left = (app.interview_date - today).days
        if left > INTERVIEW_WINDOW_DAYS:
            break
        stage = left if left <= 1 else INTERVIEW_WINDOW_DAYS
        when = "today" if left == 0 else ("tomorrow" if left == 1 else f"in {left} days")
        suffix = "" if stage == INTERVIEW_WINDOW_DAYS else f"-{stage}"
        at = _day_start(app.interview_date - timedelta(days=stage))
        if app.updated_at and app.updated_at > at:
            at = app.updated_at
        items.append({"id": f"interview-{app.slug}-{app.interview_date.isoformat()}{suffix}", "kind": "interview_upcoming",
                      "title": f"{app.name} interview {when}",
                      "detail": "Rehearse 'Tell me about yourself' and take one live AI mock before the day.",
                      "href": "/mba/gdpi/tmay", "at": at})
    return items


def compute(db: SafeFirestore, user: CurrentUser) -> list[dict[str, Any]]:
    bank = get_bank(db)
    now = utcnow()
    today = local_date(now)
    today_start = _day_start(today)
    items: list[dict[str, Any]] = []

    attempts = user_attempts(db, bank, user)
    live = next((a for a in attempts if a.get("status") == "in_progress"), None)
    if live:
        items.append({"id": f"resume-{live['id']}", "kind": "resume_mock", "title": f"Resume {live.get('title') or 'your mock'}",
                      "detail": "Your mock is still running; the timer keeps going on the server.",
                      "href": f"/mba/mocks/attempts/{live['id']}", "at": parse_iso(live.get("startedAt")) or today_start})

    # Plan: today's open tasks, and open tasks from earlier days of this week.
    week = week_start_of(today)
    tasks = [t for _, t, _ in _week_tasks(db, user.user_id, week)]
    open_today = [t for t in tasks if t.get("status") == "pending" and t.get("date") == today.isoformat()]
    earlier = [t for t in tasks if t.get("status") == "pending" and (parse_day(t.get("date")) or today) < today]
    if open_today:
        minutes = sum(int(t.get("minutes") or 0) for t in open_today)
        items.append({"id": f"plan-today-{today.isoformat()}", "kind": "plan_today",
                      "title": f"{_plural(len(open_today), 'task')} on today's plan",
                      "detail": f"About {minutes} min. First up: {open_today[0].get('title') or 'study task'}.",
                      "href": "/mba/planner", "at": today_start})
    if earlier:
        items.append({"id": f"plan-earlier-{today.isoformat()}", "kind": "plan_overdue",
                      "title": f"{_plural(len(earlier), 'task')} from earlier this week still open",
                      "detail": "Do them, move them to another day, or skip them. The plan adapts.",
                      "href": "/mba/planner", "at": today_start})

    due = sum(1 for s in user_stats(db, user.user_id).values() if is_due(s, now))
    if due:
        items.append({"id": f"mistakes-{today.isoformat()}", "kind": "mistakes_due", "title": f"{_plural(due, 'mistake')} due for review",
                      "detail": "Spaced review: retry them while they're fresh.", "href": "/mba/mistakes?due=true", "at": today_start})

    profile = load_profile(db, user.user_id)
    timeline = season.exam_timeline(profile)
    if timeline and today <= timeline.exam_date:
        countdown = _countdown(timeline.exam_date, today, timeline.source, timeline.label)
        if countdown:
            items.append(countdown)
    elif timeline:
        declared = cat_result_update(db, timeline)
        result = season.result_info(timeline, declared)
        for item in (_exam_done(timeline, today, result),
                     _result_entry(timeline, result, profile, parse_iso((declared or {}).get("publishedAt")))):
            if item:
                items.append(item)
    items.extend(_interviews(season.season_apps(timeline, application_states(db, user.user_id)), today))

    shortlist = (get_doc(db, SHORTLISTS, user.user_id) or {}).get("items")
    institutes = known_institutes(db) if isinstance(shortlist, dict) and shortlist else {}
    for slug, entry in (shortlist.items() if isinstance(shortlist, dict) else []):
        if not isinstance(entry, dict) or entry.get("status") in ("declined", "offer"):
            continue
        deadline = parse_day(entry.get("deadline"))
        if deadline is None or not 0 <= (deadline - today).days <= DEADLINE_WINDOW_DAYS:
            continue
        inst = institutes.get(slug)
        name = (inst.shortName or inst.name) if inst else slug.replace("-", " ").title()
        left = (deadline - today).days
        when = "today" if left == 0 else ("tomorrow" if left == 1 else f"in {left} days")
        created = parse_iso(entry.get("createdAt")) or today_start
        items.append({"id": f"deadline-{slug}-{deadline.isoformat()}", "kind": "shortlist_deadline",
                      "title": f"{name} deadline {when}", "detail": f"Application deadline {deadline.strftime('%d %b %Y')} on your shortlist.",
                      "href": "/mba/shortlist", "at": max(created, _day_start(deadline - timedelta(days=DEADLINE_WINDOW_DAYS)))})

    attempted_papers = {a.get("paperId") for a in attempts}
    for paper_id, paper in bank.papers.items():
        published = parse_iso(paper.get("publishedAt"))
        if not published or published > now or now - published > timedelta(days=NEW_MOCK_WINDOW_DAYS) or paper_id in attempted_papers:
            continue
        title = paper.get("title") if isinstance(paper.get("title"), str) and paper["title"].strip() else "A new mock"
        items.append({"id": f"new-mock-{paper_id}", "kind": "new_mock", "title": f"New mock: {title.strip()}",
                      "detail": "Full mock and sectionals are ready in Mock Tests.", "href": "/mba/mocks", "at": published})
    items.extend(counsellor_notifications(db, user.user_id))  # counsellor assigned / request status changed
    items.extend(doubt_notifications(db, user.user_id))  # replies on the student's doubts / group posts
    items.extend(ticket_notifications(db, user.user_id))  # support replies on help-centre tickets
    items.extend(exam_update_notifications(db, profile))  # admin-posted official exam updates for the student's exams
    return items


def _state(db: SafeFirestore, user_id: str) -> tuple[datetime | None, set[str]]:
    doc = get_doc(db, STATE, user_id) or {}
    dismissed = {d for d in doc.get("dismissed") or [] if isinstance(d, str)}
    return parse_iso(doc.get("lastSeenAt")), dismissed


@router.get("/me/notifications", response_model=NotificationsResponse)
def get_notifications(user: CurrentUser = Depends(student), db: SafeFirestore = Depends(get_db)) -> dict[str, Any]:
    last_seen, dismissed = _state(db, user.user_id)
    rows = []
    for item in compute(db, user):
        if item["id"] in dismissed:
            continue
        at: datetime = item["at"]
        rows.append({**item, "at": iso(at), "unread": last_seen is None or at > last_seen, "_sort": at})
    rows.sort(key=lambda r: (not r["unread"], -r["_sort"].timestamp()))
    for r in rows:
        r.pop("_sort")
    return {"items": rows, "unreadCount": sum(1 for r in rows if r["unread"]), "lastSeenAt": iso(last_seen) if last_seen else None}


@router.patch("/me/notifications/seen", response_model=SeenResponse)
def mark_seen(body: SeenInput | None = Body(default=None), user: CurrentUser = Depends(student),
              db: SafeFirestore = Depends(get_db)) -> dict[str, Any]:
    stamp = iso(utcnow())
    ids = [i for i in (body.dismissIds if body else []) if isinstance(i, str) and 0 < len(i) <= 200]

    def mutate(current: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
        dismissed = [d for d in (current or {}).get("dismissed") or [] if isinstance(d, str)]
        for i in ids:
            if i not in dismissed:
                dismissed.append(i)
        dismissed = dismissed[-MAX_DISMISSED:]
        doc = {"userId": user.user_id, "lastSeenAt": stamp, "dismissed": dismissed, "updatedAt": stamp}
        return doc, {"lastSeenAt": stamp, "dismissed": len(dismissed)}

    return occ_update(db, STATE, user.user_id, mutate)
