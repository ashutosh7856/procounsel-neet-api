"""Answer keys: answers and solutions only for logged-in accounts, never edge-cached."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.auth import CurrentUser, get_current_user
from api.db import get_db
from api.main import EDGE_CACHEABLE, app
from api.mba import answer_keys
from scripts.mba.seed_answer_key import problems

from .fakes import fake_db

PATH = "/api/v1/mba/answer-keys/cat-2026"
STORED = {
    "exam": "CAT",
    "updated": "2026-12-07",
    "answers": {
        "s1-qa-01": {"answer": "Option 2 (12)", "solution": "Because 3 x 4 = 12."},
        "s1-qa-02": {"answer": "  ", "solution": "No answer, so it is left out."},
        "bad id!": {"answer": "x", "solution": "y"},
        "s1-qa-03": "not an object",
    },
    "updatedAt": "2026-12-07T10:00:00+00:00",
}


@pytest.fixture
def client():
    safe, raw = fake_db()
    raw.collection("mbaAnswerKeys").document("cat-2026").set(STORED)
    app.dependency_overrides[get_db] = lambda: safe
    answer_keys.clear_cache()
    yield TestClient(app), raw
    app.dependency_overrides.clear()
    answer_keys.clear_cache()


def sign_in(role: str) -> None:
    app.dependency_overrides[get_current_user] = lambda: CurrentUser("u1", "7000000001", role)


def test_without_a_login_there_are_no_answers(client):
    api, _ = client
    res = api.get(PATH)
    assert res.status_code == 401
    assert "Option 2" not in res.text


@pytest.mark.parametrize("role", ["mbaStudent", "user", "counsellor"])
def test_any_logged_in_account_gets_the_well_formed_answers(client, role):
    api, _ = client
    sign_in(role)
    res = api.get(PATH)
    assert res.status_code == 200
    assert res.json() == {
        "id": "cat-2026",
        "exam": "CAT",
        "updated": "2026-12-07",
        "answers": {"s1-qa-01": {"answer": "Option 2 (12)", "solution": "Because 3 x 4 = 12."}},
    }
    assert res.headers["cache-control"] == "private, no-store"


def test_unknown_or_malformed_keys_are_404(client):
    api, _ = client
    sign_in("user")
    assert api.get("/api/v1/mba/answer-keys/xat-2027").status_code == 404
    assert api.get("/api/v1/mba/answer-keys/CAT_2026").status_code == 404


def test_cached_copy_refreshes_after_the_cache_window(client, monkeypatch):
    api, raw = client
    sign_in("user")
    clock = [1000.0]
    monkeypatch.setattr(answer_keys.time, "monotonic", lambda: clock[0])
    assert api.get(PATH).json()["answers"]["s1-qa-01"]["answer"] == "Option 2 (12)"
    raw.collection("mbaAnswerKeys").document("cat-2026").set(
        {**STORED, "answers": {"s1-qa-01": {"answer": "Option 3 (15)", "solution": "Corrected."}}}
    )
    assert api.get(PATH).json()["answers"]["s1-qa-01"]["answer"] == "Option 2 (12)"
    clock[0] += answer_keys.CACHE_SECONDS + 1
    assert api.get(PATH).json()["answers"]["s1-qa-01"]["answer"] == "Option 3 (15)"


def test_never_edge_cacheable():
    assert not EDGE_CACHEABLE.match(PATH)


def test_seed_file_validation():
    good = {"id": "cat-2026", "exam": "CAT", "updated": "2026-12-07",
            "answers": {"s1-qa-01": {"answer": "A", "solution": "B"}}}
    assert problems(good) == []
    bad = {**good, "id": "CAT 2026", "updated": "7 Dec", "answers": {"s1-qa-01": {"answer": "A"}, "x y": {}}}
    assert problems(bad) == [
        "id must be lowercase letters, digits and dashes, e.g. cat-2026",
        "updated must be a date, YYYY-MM-DD",
        "s1-qa-01: solution is missing",
        "'x y': not a valid question id",
    ]
