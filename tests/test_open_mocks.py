"""Free JEE Main / NEET mocks: any logged-in student (role "user") can take them; MBA content stays mbaStudent-only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.auth import CurrentUser
from api.db import get_db
from api.main import app
from api.mba.deps import test_taker as taker
from api.mba.exams import derive_tests
from api.mba.store import get_bank, invalidate_bank
from scripts.mba.paper_format import build_paper_docs

from .fakes import fake_db

CONFIG = Path(__file__).resolve().parents[1] / "data" / "mba" / "exams-config"
SOURCE = {"kind": "original", "title": "test"}


def _mcq(key: str, answer: str = "A") -> dict:
    return {"key": key, "type": "MCQ", "stemHtml": f"<p>{key}</p>", "answer": answer, "solutionHtml": "<p>why</p>",
            "options": [{"id": o, "textHtml": o} for o in "ABCD"], "source": SOURCE}


def _paper(paper_id: str, exam_id: str, sections: list[str], tita: bool = False) -> dict:
    questions = []
    for sid in sections:
        questions += [{**_mcq(f"{sid}-1"), "section": sid}, {**_mcq(f"{sid}-2", "B"), "section": sid}]
        if tita:
            questions.append({"key": f"{sid}-3", "section": sid, "type": "TITA", "stemHtml": "<p>n</p>", "answer": "12",
                              "solutionHtml": "<p>12</p>", "source": SOURCE})
    year = 2026 if exam_id != "cat" else 2025
    return {"paper": {"id": paper_id, "examId": exam_id, "title": paper_id, "examVersionYear": year, "source": SOURCE},
            "sets": [], "questions": questions}


@pytest.fixture
def client():
    safe, raw = fake_db()
    for exam_id in ("jee-main", "neet-ug"):
        raw.collection("mbaExams").document(exam_id).set(json.loads((CONFIG / f"{exam_id}.json").read_text()))
    cat = json.loads((Path(__file__).resolve().parents[1] / "data" / "mba" / "cat_exam.json").read_text())
    raw.collection("mbaExams").document("cat").set(cat)
    for content in (_paper("t-jee", "jee-main", ["PHY", "CHEM", "MATH"], tita=True),
                    _paper("t-neet", "neet-ug", ["PHY", "CHEM", "BOT", "ZOO"]),
                    _paper("t-cat", "cat", ["VARC", "DILR", "QA"])):
        paper, _sets, questions, _warnings = build_paper_docs(content, publish=True)
        for q in questions:
            raw.collection("mbaQuestions").document(q["id"]).set(q)
        raw.collection("mbaPapers").document(paper["id"]).set(paper)
    app.dependency_overrides[get_db] = lambda: safe
    invalidate_bank()
    yield TestClient(app), safe
    app.dependency_overrides.clear()
    invalidate_bank()


def sign_in(role: str, user_id: str = "u1") -> None:
    app.dependency_overrides[taker] = lambda: CurrentUser(user_id, "7000000001", role)


def test_shared_timer_exams_get_practice_subject_tests(client):
    _, safe = client
    tests = derive_tests(get_bank(safe))
    full = tests["t-jee-full"]
    assert full["durationMinutes"] == 180 and full["questionCount"] == 9
    assert [b["sectionIds"] for b in full["timerBlocks"]] == [["PHY", "CHEM", "MATH"]]
    for sid, name in (("phy", "Physics"), ("chem", "Chemistry"), ("math", "Mathematics")):
        sub = tests[f"t-jee-{sid}"]
        assert sub["kind"] == "sectional" and sub["durationMinutes"] == 60 and sub["questionCount"] == 3
        assert sub["title"] == f"t-jee — {name} test"
    assert {tid for tid in tests if tid.startswith("t-neet-")} == {"t-neet-full", "t-neet-phy", "t-neet-chem",
                                                                    "t-neet-bot", "t-neet-zoo"}
    assert tests["t-neet-bot"]["durationMinutes"] == 45
    assert tests["t-cat-varc"]["title"] == "t-cat — VARC sectional"  # MBA titles unchanged


def test_a_regular_student_lists_jee_and_neet_but_not_mba_tests(client):
    api, _ = client
    sign_in("user")
    res = api.get("/api/v1/mba/tests", params={"examId": "jee-main"})
    assert res.status_code == 200
    assert {t["id"] for t in res.json()["tests"]} == {"t-jee-full", "t-jee-phy", "t-jee-chem", "t-jee-math"}
    assert api.get("/api/v1/mba/tests", params={"examId": "neet-ug"}).status_code == 200
    assert api.get("/api/v1/mba/tests", params={"examId": "cat"}).status_code == 403
    assert api.get("/api/v1/mba/tests").status_code == 403  # default examId is cat


def test_a_regular_student_cannot_start_an_mba_test(client):
    api, _ = client
    sign_in("user")
    assert api.post("/api/v1/mba/attempts", json={"testId": "t-cat-full"}).status_code == 403
    assert api.post("/api/v1/mba/attempts", json={"testId": "no-such-drill"}).status_code == 403


def test_mba_students_keep_access_to_everything(client):
    api, _ = client
    sign_in("mbaStudent")
    assert api.get("/api/v1/mba/tests", params={"examId": "cat"}).status_code == 200
    assert api.get("/api/v1/mba/tests", params={"examId": "jee-main"}).status_code == 200


@pytest.mark.parametrize("role", ["counsellor", "schoolStudent"])
def test_other_roles_are_refused(client, role):
    api, _ = client
    app.dependency_overrides.pop(taker, None)
    from api.auth import get_current_user
    app.dependency_overrides[get_current_user] = lambda: CurrentUser("c1", "7000000002", role)
    assert api.get("/api/v1/mba/tests", params={"examId": "jee-main"}).status_code == 403


def test_full_jee_attempt_scores_plus_four_minus_one_and_hides_answers_until_submit(client):
    api, _ = client
    sign_in("user")
    att = api.post("/api/v1/mba/attempts", json={"testId": "t-jee-full"})
    assert att.status_code == 200
    body = att.json()
    assert "solution" not in att.text and "correctAnswer" not in att.text
    responses = [
        {"questionId": "t-jee-phy-1", "answer": "A", "markedForReview": False, "timeSpentMs": 1000},   # +4
        {"questionId": "t-jee-phy-2", "answer": "A", "markedForReview": False, "timeSpentMs": 1000},   # -1
        {"questionId": "t-jee-math-3", "answer": "12.0", "markedForReview": False, "timeSpentMs": 1000},  # +4 numeric
        {"questionId": "t-jee-chem-3", "answer": "7", "markedForReview": False, "timeSpentMs": 1000},  # -1 numeric
    ]
    saved = api.patch(f"/api/v1/mba/attempts/{body['id']}/responses", json={"seq": 1, "responses": responses})
    assert saved.status_code == 200, saved.text
    result = api.post(f"/api/v1/mba/attempts/{body['id']}/submit")
    assert result.status_code == 200, result.text
    assert result.json()["score"] == 6 and result.json()["maxScore"] == 36
    assert result.json()["examId"] == "jee-main"
    assert any(q.get("correctAnswer") == "B" for q in result.json()["questions"])
    listed = api.get("/api/v1/mba/me/attempts").json()["attempts"]
    assert [a["testId"] for a in listed] == ["t-jee-full"]


def test_another_student_cannot_read_the_attempt(client):
    api, _ = client
    sign_in("user", "u1")
    attempt_id = api.post("/api/v1/mba/attempts", json={"testId": "t-neet-phy"}).json()["id"]
    sign_in("user", "u2")
    assert api.get(f"/api/v1/mba/attempts/{attempt_id}").status_code == 404
    assert api.get(f"/api/v1/mba/attempts/{attempt_id}/result").status_code == 404
