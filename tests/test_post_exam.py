"""After the exam: phase, dashboard, planner fallback and notifications (no network, in-memory database)."""
from datetime import date

import pytest

from api.mba import dashboard, notifications, phase, planner
from api.mba.planner import PlanInputs, build_week_plan, interview_day

from .conftest import USER, at

CAT = date(2026, 11, 29)  # data/mba/exams/cat.json
PROFILE = {"targetExam": "cat", "currentLevel": "intermediate", "weeklyStudyHours": 10, "studyDays": [1, 2, 3, 4, 5, 6],
           "createdAt": "2026-08-01T00:00:00.000Z", "updatedAt": "2026-08-01T00:00:00.000Z"}


def test_official_dates_come_from_the_bulletin_data():
    assert phase.official_cat_date() == CAT
    line = phase.official_cat_result()
    assert line["expectedText"] == "Likely by the first week of January 2027" and line["tentative"] is True
    assert line["sourceUrl"].startswith("https://") and "Bulletin" in line["sourceTitle"]


@pytest.mark.parametrize("today, expected, days_to, days_since", [
    (date(2026, 11, 1), "preparing", 28, None),
    (CAT, "exam_day", 0, None),
    (date(2026, 11, 30), "awaiting_result", None, 1),
    (date(2027, 1, 20), "awaiting_result", None, 52),
])
def test_phase_by_date(today, expected, days_to, days_since):
    timeline = phase.exam_timeline({"examDate": CAT.isoformat()})
    assert phase.derive_phase(today, timeline) == expected
    assert phase.days_to_exam(today, timeline) == days_to
    assert phase.days_since_exam(today, timeline) == days_since


def test_other_exam_dates_are_generic_not_cat():
    xat = phase.exam_timeline({"examDate": "2027-01-04"})
    assert xat.source == "profile" and not xat.is_official_cat and xat.label == "your exam"
    assert phase.result_info(xat) is None  # no CAT result line for another exam
    assert phase.derive_phase(date(2026, 12, 1), xat) == "preparing"
    official = phase.exam_timeline(None)
    assert official.source == "official" and official.label == "CAT"
    assert phase.result_info(official, {"sourceUrl": "https://iimcat.ac.in/x"})["declared"] is True


def _dash(api, db, monkeypatch, day, profile=PROFILE):
    db.data.setdefault("mbaProfiles", {})["u1"] = {**profile, "userId": "u1"}
    monkeypatch.setattr(dashboard, "utcnow", lambda: at(day))
    res = api.get("/api/v1/mba/me/dashboard")
    assert res.status_code == 200, res.text
    return res.json()


def test_dashboard_before_the_exam_keeps_the_countdown(api, db, monkeypatch):
    out = _dash(api, db, monkeypatch, "2026-11-20", {**PROFILE, "examDate": "2026-11-29"})
    assert out["phase"] == "preparing" and out["daysToExam"] == 9 and out["examLabel"] == "CAT"
    assert all(p["kind"] not in ("check_percentile", "interview_prep") for p in out["priorities"])


def test_dashboard_on_exam_day(api, db, monkeypatch):
    out = _dash(api, db, monkeypatch, "2026-11-29", {**PROFILE, "examDate": "2026-11-29"})
    assert out["phase"] == "exam_day" and out["daysToExam"] == 0
    assert [p["kind"] for p in out["priorities"]] == ["check_percentile"]


def test_dashboard_after_the_exam_is_not_stuck_on_zero(api, db, monkeypatch):
    out = _dash(api, db, monkeypatch, "2026-12-01", {**PROFILE, "examDate": "2026-11-29"})
    assert out["phase"] == "awaiting_result"
    assert out["daysToExam"] is None and out["daysSinceExam"] == 2 and out["examDate"] == "2026-11-29"
    assert out["result"]["expectedText"] == "Likely by the first week of January 2027" and out["result"]["declared"] is False
    assert [p["kind"] for p in out["priorities"]] == ["check_percentile", "explore_colleges", "interview_prep"]
    assert out["priorities"][0]["href"] == "/cat-percentile-predictor"


def test_dashboard_without_a_profile_date_uses_the_official_cat_date(api, db, monkeypatch):
    out = _dash(api, db, monkeypatch, "2026-12-01")
    assert out["phase"] == "awaiting_result" and out["examDateSource"] == "official" and out["daysToExam"] is None


def test_result_declared_from_an_official_update(api, db, monkeypatch):
    db.data["mbaExamUpdates"] = {"r1": {"exam": "cat", "kind": "result", "title": "CAT 2026 result declared",
                                        "sourceUrl": "https://iimcat.ac.in/", "status": "published",
                                        "publishedAt": "2027-01-05T10:00:00.000Z"}}
    out = _dash(api, db, monkeypatch, "2027-01-06", {**PROFILE, "examDate": "2026-11-29"})
    assert out["result"]["declared"] is True and out["result"]["declaredSourceUrl"] == "https://iimcat.ac.in/"
    assert "first week" not in out["priorities"][0]["detail"]


# ---------------------------------------------------------------- planner
def _inputs(week_start, today, **kw):
    base = dict(week_start=week_start, today=today, exam_date=CAT, exam_date_source="official", weekly_hours=10,
                study_days=[1, 2, 3, 4, 5, 6], level="beginner", sections={}, mistakes_due=4, mocks_submitted=0)
    return PlanInputs(**{**base, **kw})


def test_planner_after_the_exam_plans_interview_prep_not_nothing():
    specs, basis = build_week_plan(_inputs(date(2026, 11, 30), date(2026, 11, 30)))
    kinds = {s["type"] for s in specs}
    assert specs and kinds <= {"wat_practice", "pi_practice", "mock_interview"}
    assert {"wat_practice", "pi_practice", "mock_interview"} <= kinds
    assert basis["mocksThisWeek"] == 0
    assert any("is over" in r and "interview prep" in r for r in basis["rules"])
    assert not any("mistake" in r for r in basis["rules"])  # no exam-practice rules after the exam
    per_day = {}
    for s in specs:
        per_day[s["date"]] = per_day.get(s["date"], 0) + s["minutes"]
    assert max(per_day.values()) <= planner.INTERVIEW_DAY_MAX
    assert all(s["href"].startswith("/mba/gdpi") for s in specs)


def test_planner_exam_week_keeps_exam_day_empty_and_preps_after_it():
    exam = date(2026, 12, 2)  # a Wednesday
    specs, _ = build_week_plan(_inputs(date(2026, 11, 30), date(2026, 11, 30), exam_date=exam, exam_date_source="profile",
                                       exam_label="your exam"))
    by_day = {}
    for s in specs:
        by_day.setdefault(s["date"], set()).add(s["type"])
    assert "2026-12-02" not in by_day
    assert by_day["2026-12-01"] == {"revise_mistakes"}  # the eve: light revision
    assert by_day["2026-12-03"] <= {"wat_practice", "pi_practice", "mock_interview"}


def test_planner_rotation_is_stable_when_regenerated_mid_week():
    monday, _ = build_week_plan(_inputs(date(2026, 11, 30), date(2026, 11, 30)))
    thursday, _ = build_week_plan(_inputs(date(2026, 11, 30), date(2026, 12, 3)))
    later = lambda specs: [(s["date"], s["type"], s["title"]) for s in specs if s["date"] >= "2026-12-03"]
    assert later(monday) == later(thursday)


def test_interview_day_fits_the_time():
    assert interview_day(0, 10, set()) == []
    assert interview_day(3, 30, set()) == ["pi"]  # live mock (45 min) does not fit in 30
    assert interview_day(1, 60, set()) == ["wat"]  # odd days: no extra rehearsal
    assert interview_day(2, 60, set()) == ["pi", "tmay"]
    assert interview_day(1, 60, {"wat_practice"}) == []  # the student already has a WAT task that day


def test_pre_exam_plan_is_unchanged():
    specs, basis = build_week_plan(_inputs(date(2026, 10, 5), date(2026, 10, 5)))
    assert {s["type"] for s in specs} & {"full_mock", "practice"}
    assert not {s["type"] for s in specs} & {"wat_practice", "pi_practice", "mock_interview"}
    assert basis["mocksThisWeek"] >= 1


# ---------------------------------------------------------------- notifications
def test_one_exam_done_note_then_quiet():
    timeline = phase.exam_timeline({"examDate": "2026-11-29"})
    result = phase.result_info(timeline)
    first = notifications._exam_done(timeline, date(2026, 11, 30), result)
    again = notifications._exam_done(timeline, date(2026, 12, 9), result)
    assert first["id"] == again["id"] == "exam-done-2026-11-29"  # same id every day: read once, never repeated
    assert first["at"] == again["at"]
    assert "first week of January 2027" in first["title"]
    assert notifications._exam_done(timeline, CAT, result) is None
    assert notifications._exam_done(timeline, date(2027, 2, 1), result) is None  # window over
    assert notifications._exam_done(timeline, date(2026, 12, 9), {**result, "declared": True}) is None
    generic = notifications._exam_done(phase.exam_timeline({"examDate": "2027-01-04"}), date(2027, 1, 5), None)
    assert "CAT" not in generic["title"] and "interview prep" in generic["detail"]


def test_notifications_endpoint_after_the_exam(api, db, monkeypatch):
    db.data.setdefault("mbaProfiles", {})["u1"] = {**PROFILE, "examDate": "2026-11-29", "userId": "u1"}
    monkeypatch.setattr(notifications, "utcnow", lambda: at("2026-12-01"))
    items = api.get("/api/v1/mba/me/notifications").json()["items"]
    kinds = [i["kind"] for i in items]
    assert "cat_countdown" not in kinds and kinds.count("exam_done") == 1
