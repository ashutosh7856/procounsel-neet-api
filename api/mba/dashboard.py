"""Student dashboard aggregated from mbaQuestionStats + mbaAttempts.

After the exam date the dashboard reports the post-exam phase (phase.py) and its priorities switch from exam
practice to what matters next: the percentile estimate, colleges and interview prep.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends

from api.auth import CurrentUser
from api.db import SafeFirestore, get_db

from . import phase as season
from .applications import _outcome
from .attempts import summary, user_attempts
from .deps import student
from .exam_updates import cat_result_update
from .models import SECTION_IDS, Dashboard
from .profile import load_profile
from .questions import daily_question_ids
from .shortlist import SHORTLISTS, _items, known_institutes
from .stats import has_answered, is_due
from .store import get_bank, get_doc, local_date, parse_iso, user_stats, utcnow

router = APIRouter()

WEAK_SECTION_MIN_ATTEMPTED = 5
WEAK_SECTION_ACCURACY = 0.6
SECTION_NAMES = {"VARC": "Verbal Ability & Reading Comprehension", "DILR": "Data Interpretation & Logical Reasoning", "QA": "Quantitative Ability"}


TMAY_HREF = "/mba/gdpi/tmay"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _when(day: date, today: date) -> str:
    left = (day - today).days
    return "today" if left == 0 else "tomorrow" if left == 1 else f"on {day.strftime('%d %b')} ({left} days)"


def application_states(db: SafeFirestore, user_id: str) -> list[season.AppState]:
    """Admission progress per shortlisted institute (one shortlist read; names from the institute list)."""
    entries = _items(get_doc(db, SHORTLISTS, user_id))
    if not entries:
        return []
    institutes = known_institutes(db)
    out = []
    for slug, raw in entries.items():
        if not isinstance(raw, dict):
            continue
        inst = institutes.get(slug)
        name = (inst.shortName or inst.name) if inst else slug.replace("-", " ").title()
        out.append(season.app_state(slug, name, _outcome(raw), raw.get("status")))
    return out


def phase_priorities(phase: str, today: date, timeline: season.ExamTimeline | None, result: dict[str, Any] | None,
                     profile: dict[str, Any] | None, apps: list[season.AppState]) -> list[dict[str, str]]:
    """Three things that matter most in this phase of the season (exam day: one). No practice drills."""
    label = timeline.label if timeline else "CAT"
    cat = season.current_cat_result(profile, timeline)
    if phase == "exam_day":
        return [{
            "kind": "check_percentile", "title": "After the exam: estimate your percentile",
            "detail": "Once your response sheet is out, the percentile predictor turns your score into an estimate.",
            "href": "/cat-percentile-predictor",
        }]
    tmay = {"kind": "tmay", "title": "Build 'Tell me about yourself'",
            "detail": "Draft it from your profile, keep it to 60 to 90 seconds and rehearse it aloud.", "href": TMAY_HREF}
    colleges = {"kind": "explore_colleges", "title": "See which colleges fit",
                "detail": "Check IIMs' published CAT minimums against your percentile and shortlist where to apply.",
                "href": "/mba/colleges"}
    enter = {"kind": "enter_result", "title": "Enter your CAT result",
             "detail": "Add your overall and sectional percentiles once; colleges, interview prep and your counsellor use them.",
             "href": "/mba/dashboard#cat-result"}

    if phase == "awaiting_result":
        if result and result["declared"] and not cat:
            return [enter, colleges, tmay]
        expected = ""
        if result and not result["declared"]:
            expected = f"Results: {result['expectedText'][0].lower()}{result['expectedText'][1:]} (tentative). "
        estimate = {"kind": "check_percentile",
                    "title": "Estimate your CAT percentile" if label == "CAT" else "Estimate your percentile",
                    "detail": expected + "Use your response-sheet score in the percentile predictor while you wait.",
                    "href": "/cat-percentile-predictor"}
        return [estimate, colleges, tmay]

    if phase == "calls":
        first = ({"kind": "check_eligibility", "title": f"Check IIM minimums for {cat['overall']:g} percentile",
                  "detail": "See where your overall and sectional percentiles meet each IIM's published minimum.",
                  "href": "/mba/colleges"} if cat else enter)
        applied = sum(1 for a in apps if a.applied)
        track = {"kind": "track_applications", "title": "Track applications and calls",
                 "detail": (f"{_plural(len(apps), 'college')} on your shortlist, {applied} applied. Log each WAT / PI call as it arrives."
                            if apps else "Shortlist colleges, then log each WAT / PI call as it arrives."),
                 "href": "/mba/shortlist"}
        return [first, track, tmay]

    if phase == "interviews":
        upcoming = season.upcoming_interviews(today, apps)
        past = season.interviews_to_mark(today, apps)
        undated = [a for a in apps if a.interview_pending and a.interview_date is None]
        if upcoming:
            nxt = upcoming[0]
            first = {"kind": "next_interview", "title": f"{nxt.name} interview {_when(nxt.interview_date, today)}",
                     "detail": "Rehearse your 'Tell me about yourself' and 'Why MBA' answers, and read up on the institute.",
                     "href": TMAY_HREF}
        elif past:
            others = f" ({_plural(len(past) - 1, 'other interview')} too)" if len(past) > 1 else ""
            first = {"kind": "mark_interview_done", "title": f"How did your {past[0].name} interview go?",
                     "detail": f"Mark it done or log the result on your shortlist{others}, so your next steps stay current.",
                     "href": "/mba/shortlist"}
        else:
            first = {"kind": "add_interview_dates", "title": "Add your interview dates",
                     "detail": f"{_plural(len(undated), 'call')} without an interview date. Add them to see what is next.",
                     "href": "/mba/shortlist"}
        return [first,
                {"kind": "live_mock", "title": "Take a live AI mock interview",
                 "detail": "A full panel with follow-up questions, then a report on what to fix.", "href": "/mba/gdpi/live"},
                {"kind": "wat_practice", "title": "Write one timed WAT essay",
                 "detail": "Most WAT rounds are 15 to 30 minutes on a general topic. Practise against the clock.",
                 "href": "/mba/gdpi/wat"}]

    # decisions
    open_admits = [a for a in apps if a.result == "admit" and a.decision is None]
    waiting = [a for a in apps if a.interview_done and a.result is None]
    if open_admits:
        first = {"kind": "decide_offer", "title": f"Decide on your {open_admits[0].name} admit",
                 "detail": "Check the acceptance deadline and fee on the offer letter, then record accept or decline.",
                 "href": "/mba/shortlist"}
    elif waiting:
        first = {"kind": "log_results", "title": f"{_plural(len(waiting), 'result')} to come",
                 "detail": "Log each admit, waitlist or rejection as it arrives, so your plan stays current.",
                 "href": "/mba/shortlist"}
    else:
        first = {"kind": "log_results", "title": "Review your admission results",
                 "detail": "Every result you log keeps your next steps current.", "href": "/mba/shortlist"}
    compare = {"kind": "compare_offers", "title": "Compare your options",
               "detail": "Fees, intake and median salaries, each from the institute's own documents.", "href": "/mba/colleges"}
    third = ({"kind": "live_mock", "title": "Stay interview-ready",
              "detail": "Waitlisted or with calls still to come? One live AI mock a week keeps you sharp.", "href": "/mba/gdpi/live"}
             if any(a.result == "waitlist" for a in apps) else
             {"kind": "track_applications", "title": "Keep your shortlist up to date",
              "detail": "Mark accepted and declined offers so the counsellor sees where you stand.", "href": "/mba/shortlist"})
    return [first, compare, third]


def streak(active_days: set[str], today: date) -> dict[str, Any]:
    """Consecutive active days ending today (or yesterday, if today isn't done yet)."""
    if not active_days:
        return {"current": 0, "lastActiveDate": None}
    last = max(active_days)
    day = today if today.isoformat() in active_days else today - timedelta(days=1)
    current = 0
    while day.isoformat() in active_days:
        current += 1
        day -= timedelta(days=1)
    return {"current": current, "lastActiveDate": last}


@router.get("/me/dashboard", response_model=Dashboard)
def dashboard(user: CurrentUser = Depends(student), db: SafeFirestore = Depends(get_db)) -> dict[str, Any]:
    bank = get_bank(db)
    now = utcnow()
    today = local_date(now)
    profile = load_profile(db, user.user_id)
    stats = user_stats(db, user.user_id)
    attempts = user_attempts(db, bank, user)

    # The profile's exam date, else the official CAT date; null days once it is over (no "0 days" after the exam).
    timeline = season.exam_timeline(profile)
    apps = season.season_apps(timeline, application_states(db, user.user_id))  # this season's outcomes only
    has_result = season.current_cat_result(profile, timeline) is not None
    phase = season.derive_phase(today, timeline, has_result, apps)
    result = season.result_info(timeline, cat_result_update(db, timeline)) if phase != "preparing" else season.result_info(timeline)

    # Per section: distinct questions answered, and how many of those were last answered correctly.
    sections = []
    for section_id in SECTION_IDS:
        answered = [s for s in stats.values() if s.get("section") == section_id and has_answered(s)]
        correct = sum(1 for s in answered if s.get("lastCorrect") is True)
        sections.append({
            "id": section_id,
            "attempted": len(answered),
            "correct": correct,
            "accuracy": round(correct / len(answered), 4) if answered else None,
        })

    submitted = [a for a in attempts if a.get("status") == "submitted"]
    in_progress = next((a for a in attempts if a.get("status") == "in_progress"), None)
    mistakes_due = sum(1 for s in stats.values() if is_due(s, now))
    totals = {
        "questionsAttempted": sum(1 for s in stats.values() if has_answered(s)),
        "correct": sum(1 for s in stats.values() if has_answered(s) and s.get("lastCorrect") is True),
        "bookmarked": sum(1 for s in stats.values() if s.get("bookmarked")),
        "mistakesDue": mistakes_due,
        "mocksCompleted": len(submitted),
    }

    active_days: set[str] = set()
    for s in stats.values():
        active_days.update(d for d in s.get("answeredDates") or [] if isinstance(d, str))
    for a in attempts:
        for key in ("startedAt", "submittedAt"):
            moment = parse_iso(a.get(key))
            if moment:
                active_days.add(local_date(moment).isoformat())

    priorities: list[dict[str, str]] = []
    if in_progress:
        priorities.append({
            "kind": "resume_mock", "title": f"Resume {in_progress.get('title') or 'your mock'}",
            "detail": "Your timer is running on the server.", "href": f"/mba/mocks/attempts/{in_progress['id']}",
        })
    if not submitted and not in_progress:
        priorities.append({
            "kind": "take_diagnostic", "title": "Take a diagnostic mock",
            "detail": "One full past CAT paper shows where you stand in each section.", "href": "/mba/mocks",
        })
    if mistakes_due:
        priorities.append({
            "kind": "review_mistakes", "title": f"Review {mistakes_due} mistake{'s' if mistakes_due != 1 else ''}",
            "detail": "Spaced review of questions you got wrong.", "href": "/mba/mistakes?due=true",
        })
    weak = [s for s in sections if s["attempted"] >= WEAK_SECTION_MIN_ATTEMPTED and (s["accuracy"] or 0) < WEAK_SECTION_ACCURACY]
    if weak:
        worst = min(weak, key=lambda s: s["accuracy"] or 0)
        priorities.append({
            "kind": "practice_weak_section", "title": f"Practise {worst['id']}",
            "detail": f"{SECTION_NAMES[worst['id']]} accuracy is {round((worst['accuracy'] or 0) * 100)}% over {worst['attempted']} questions.",
            "href": f"/mba/practice?section={worst['id']}",
        })
    if phase != "preparing":
        priorities = [p for p in priorities if p["kind"] == "resume_mock"] + phase_priorities(phase, today, timeline, result,
                                                                                               profile, apps)
    daily_ids = daily_question_ids(bank, today.isoformat()) if phase == "preparing" else []
    daily_done = sum(1 for qid in daily_ids if today.isoformat() in ((stats.get(qid) or {}).get("answeredDates") or []))
    if daily_ids and daily_done < len(daily_ids):
        priorities.append({
            "kind": "daily_challenge", "title": "Today's challenge",
            "detail": f"{daily_done} of {len(daily_ids)} questions done.", "href": "/mba/daily",
        })

    return {
        "profile": profile,
        "daysToExam": season.days_to_exam(today, timeline) if profile and profile.get("examDate") else None,
        "phase": phase,
        "examDate": timeline.exam_date.isoformat() if timeline else None,
        "examDateSource": timeline.source if timeline else None,
        "examLabel": timeline.label if timeline else None,
        "daysSinceExam": season.days_since_exam(today, timeline),
        "result": result,
        "interviews": [{"slug": a.slug, "name": a.name, "date": a.interview_date.isoformat(),
                        "daysLeft": (a.interview_date - today).days} for a in season.upcoming_interviews(today, apps)[:5]],
        "applications": {"shortlisted": len(apps), "applied": sum(a.applied for a in apps),
                         "calls": sum(a.called for a in apps), "interviewsDone": sum(a.interview_done for a in apps),
                         "admits": sum(a.result == "admit" for a in apps), "waitlists": sum(a.result == "waitlist" for a in apps),
                         "interviewsToMark": len(season.interviews_to_mark(today, apps))},
        "sections": sections,
        "totals": totals,
        "recentAttempts": [summary(a) for a in attempts[:5]],
        "inProgressAttempt": summary(in_progress) if in_progress else None,
        "priorities": priorities[:3],
        "streak": streak(active_days, today),
    }
