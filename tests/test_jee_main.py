"""JEE Main rank and NIT college predictor (api/jee_main.py).

The expected values were produced by the chatbot backend's own code
(proChatbot app/services/rank_predictor.py and college_predictor.py) on its
data.csv, so these tests pin the port to the service the website used before.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.jee_main import get_college_predictor
from api.main import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_health_loads_the_nit_rows(client):
    body = client.get("/api/v1/jee-main/health").json()
    assert body["status"] == "ok"
    assert body["rows_loaded"] == 32053
    assert body["source"].endswith("jee-main/josaa_nit_closing_ranks.csv")


@pytest.mark.parametrize(
    ("marks", "shift", "expected"),
    [
        (200, "moderate", {"percentile_range": [99.25, 99.55], "estimated_rank": 6000, "rank_range": [5700, 6300], "confidence": "High"}),
        (150, "easy", {"percentile_range": [97.53, 97.83], "estimated_rank": 28082, "rank_range": [27682, 28482], "confidence": "High"}),
    ],
)
def test_predict_rank_matches_the_old_service(client, marks, shift, expected):
    res = client.post("/api/v1/jee-main/predict-rank", json={"marks": marks, "shift_level": shift})
    assert res.status_code == 200
    body = res.json()
    assert body["marks"] == marks
    assert body["shift_level"] == shift
    for key, value in expected.items():
        assert body[key] == value


def test_predict_rank_low_marks_is_medium_confidence(client):
    body = client.post("/api/v1/jee-main/predict-rank", json={"marks": 90}).json()
    assert body["confidence"] == "Medium"
    assert body["shift_level"] == "moderate"


@pytest.mark.parametrize("payload", [{"marks": 301}, {"marks": -1}, {}])
def test_predict_rank_rejects_bad_marks(client, payload):
    assert client.post("/api/v1/jee-main/predict-rank", json=payload).status_code == 422


def test_predict_rank_rejects_unknown_shift(client):
    res = client.post("/api/v1/jee-main/predict-rank", json={"marks": 150, "shift_level": "brutal"})
    assert res.status_code == 400


def _assert_labels_match_ranks(colleges, user_rank):
    predictor = get_college_predictor()
    for c in colleges:
        # The label shown must be the one this closing rank earns at this rank.
        assert c["chance"] == predictor._chance(c["closing_rank"] - user_rank), c


def test_predict_colleges_by_marks(client):
    res = client.post(
        "/api/v1/jee-main/predict-colleges",
        json={"marks": 180, "shift_level": "moderate", "category": "General", "quota": "All India", "pool": "Gender-Neutral"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["estimated_rank"] == 12000
    assert len(body["colleges"]) == 10
    _assert_labels_match_ranks(body["colleges"], 12000)
    assert all(c["program_name"] == sorted(c["program_name"]) and c["program_name"] for c in body["colleges"])
    # Best chance first, then lowest closing rank.
    order = [(get_college_predictor().PRIORITY[c["chance"]], c["closing_rank"]) for c in body["colleges"]]
    assert order == sorted(order)


def test_predict_colleges_by_percentile(client):
    body = client.post(
        "/api/v1/jee-main/predict-colleges",
        json={"percentile": 97.5, "category": "GEN", "quota": "OS", "pool": "Gender-Neutral"},
    ).json()
    assert body["estimated_rank"] == 35000
    assert len(body["colleges"]) == 10
    _assert_labels_match_ranks(body["colleges"], 35000)


def test_predictor_category_quota_and_pool_filters():
    rows = get_college_predictor().predict(user_rank=15000, category="OBC-NCL", quota="HS", pool="Female-Only")
    assert rows
    _assert_labels_match_ranks(rows, 15000)
    general = get_college_predictor().predict(user_rank=15000, category="GEN", quota="OS", pool="Gender-Neutral")
    assert [(r["institute_short"], r["closing_rank"]) for r in rows] != [(r["institute_short"], r["closing_rank"]) for r in general]


def test_predictor_returns_nothing_when_no_rank_reaches():
    assert get_college_predictor().predict(user_rank=5_000_000, category="GEN", quota="OS", pool="Gender-Neutral") == []


@pytest.mark.parametrize(
    "payload",
    [
        {"category": "General", "quota": "All India", "pool": "Gender-Neutral"},
        {"marks": 150, "percentile": 97, "category": "General", "quota": "All India", "pool": "Gender-Neutral"},
        {"percentile": 101, "category": "General", "quota": "All India", "pool": "Gender-Neutral"},
        {"marks": 150},
    ],
)
def test_predict_colleges_rejects_bad_requests(client, payload):
    assert client.post("/api/v1/jee-main/predict-colleges", json=payload).status_code == 422
