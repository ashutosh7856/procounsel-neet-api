"""JEE Main rank and JoSAA college predictor (api/jee_main.py).

Ranks: the same published 2025/2026 marks-vs-percentile rows and candidate
count (13,04,653) as the website's local estimate (Website repo
src/lib/jeeRankEstimate.ts), so both give the same range for the same marks.
Colleges: JoSAA 2026 opening/closing ranks for NITs, IIITs and GFTIs.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.jee_main import get_college_predictor
from api.main import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture(scope="module")
def predictor():
    return get_college_predictor()


def _colleges(client, **body):
    payload = {"category": "GEN", "pool": "Gender-Neutral", **body}
    res = client.post("/api/v1/jee-main/predict-colleges", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def test_health_reports_the_latest_josaa_round(client):
    body = client.get("/api/v1/jee-main/health").json()
    assert body["status"] == "ok"
    assert body["rows_loaded"] > 15000
    assert body["source"].endswith("jee-main/josaa_orcr.csv")
    assert body["year"] == 2026
    assert body["round"] == 5
    assert 5 in body["rounds"]["2026"]


def test_data_covers_nit_iiit_gfti_and_no_iit(predictor):
    latest = predictor.df[(predictor.df["year"] == 2026) & (predictor.df["round"] == 5)]
    counts = latest.groupby("institute_type")["institute"].nunique().to_dict()
    assert counts["NIT"] == 32  # 31 NITs + IIEST Shibpur
    assert counts["IIIT"] >= 25
    assert counts["GFTI"] >= 50
    assert not predictor.df["institute"].str.contains("Indian Institute of Technology ").any()
    nit_states = latest[latest["institute_type"] == "NIT"].groupby("institute")["state"].first()
    assert nit_states.notna().all() and (nit_states != "").all()


def test_spot_check_nit_trichy_cse_matches_josaa(predictor):
    df = predictor.df
    row = df[
        (df["year"] == 2026)
        & (df["round"] == 5)
        & (df["institute_short"] == "NIT Tiruchirappalli")
        & (df["program_name"].str.startswith("Computer Science and Engineering"))
        & (df["quota"] == "OS")
        & (df["seat_type"] == "OPEN")
        & (df["gender"] == "Gender-Neutral")
    ]
    assert len(row) == 1
    assert int(row["opening_rank"].iloc[0]) == 103
    assert int(row["closing_rank"].iloc[0]) == 1373


@pytest.mark.parametrize(
    ("marks", "shift", "expected"),
    [
        # Same as the website's table: 200 marks ~ rank 2,838-5,568.
        (200, "moderate", {"percentile_range": [99.5731, 99.7825], "estimated_rank": 4203, "rank_range": [2838, 5568], "confidence": "High"}),
        (150, "moderate", {"percentile_range": [98.0929, 99.24], "estimated_rank": 17399, "rank_range": [9916, 24881], "confidence": "High"}),
        (50, "moderate", {"rank_range": [215112, 282442], "confidence": "Medium"}),
    ],
)
def test_predict_rank_uses_the_2025_2026_tables(client, marks, shift, expected):
    res = client.post("/api/v1/jee-main/predict-rank", json={"marks": marks, "shift_level": shift})
    assert res.status_code == 200
    body = res.json()
    assert body["marks"] == marks
    assert body["shift_level"] == shift
    for key, value in expected.items():
        assert body[key] == value


def test_predict_rank_shift_moves_the_estimate_inside_the_range(client):
    ranks = {
        shift: client.post("/api/v1/jee-main/predict-rank", json={"marks": 180, "shift_level": shift}).json()
        for shift in ("very_difficult", "difficult", "moderate", "easy")
    }
    order = [ranks[s]["estimated_rank"] for s in ("very_difficult", "difficult", "moderate", "easy")]
    assert order == sorted(order)
    low, high = ranks["moderate"]["rank_range"]
    assert all(low <= r <= high for r in order)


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


def test_states_lists_every_state_and_ut(client):
    states = client.get("/api/v1/jee-main/states").json()["states"]
    assert len(states) == 36
    assert {"Tamil Nadu", "Delhi", "Ladakh", "Goa", "Andaman and Nicobar Islands"} <= set(states)


def _assert_labels_match_ranks(colleges, user_rank, category_rank=None):
    predictor = get_college_predictor()
    for c in colleges:
        # OPEN seats close on CRL; category seats on the category rank.
        rank = user_rank if c["seat_type"].startswith("OPEN") or not category_rank else category_rank
        assert c["chance"] == predictor._chance(c["closing_rank"] - rank), c


def test_predict_colleges_by_marks_defaults(client):
    body = _colleges(client, marks=180, shift_level="moderate", quota="All India")
    assert body["year"] == 2026 and body["round"] == 5 and body["home_state"] is None
    colleges = body["colleges"]
    assert len(colleges) == 30
    _assert_labels_match_ranks(colleges, body["estimated_rank"])
    for c in colleges:
        assert c["institute_type"] in {"NIT", "IIIT", "GFTI"}
        assert c["institute"] and c["institute_short"] and c["state"]
        assert c["program_name"] == sorted(c["program_name"]) and c["program_name"]
        assert c["quota"] in {"OS", "AI"}  # no home state: OS at NITs, AI elsewhere
        assert c["seat_type"] == "OPEN"
    order = [(get_college_predictor().PRIORITY[c["chance"]], c["closing_rank"]) for c in colleges]
    assert order == sorted(order)


def test_predict_colleges_includes_iiits_and_gftis(client):
    body = _colleges(client, percentile=96.0, quota="OS", top_n=50)
    assert body["estimated_rank"] == 52186
    types = {c["institute_type"] for c in body["colleges"]}
    assert {"NIT", "IIIT", "GFTI"} <= types
    assert len(body["colleges"]) == 50
    _assert_labels_match_ranks(body["colleges"], 52186)


def test_older_year_can_be_asked_for(client):
    body = _colleges(client, percentile=99.0, quota="OS", year=2025)
    assert body["year"] == 2025 and body["round"] == 6
    assert body["colleges"]
    _assert_labels_match_ranks(body["colleges"], body["estimated_rank"])


def test_institute_types_filter(client):
    body = _colleges(client, percentile=96.0, institute_types=["GFTI"])
    assert body["colleges"] and {c["institute_type"] for c in body["colleges"]} == {"GFTI"}


@pytest.mark.parametrize("top_n", [0, 51])
def test_top_n_limits(client, top_n):
    res = client.post(
        "/api/v1/jee-main/predict-colleges",
        json={"percentile": 97, "category": "GEN", "pool": "Gender-Neutral", "top_n": top_n},
    )
    assert res.status_code == 422


def test_home_state_gives_hs_at_home_and_os_elsewhere(client, predictor):
    body = _colleges(client, percentile=99.0, home_state="tamil nadu", top_n=50)
    assert body["home_state"] == "Tamil Nadu"
    by_short = {c["institute_short"]: c for c in body["colleges"]}
    assert by_short["NIT Tiruchirappalli"]["quota"] == "HS"
    for c in body["colleges"]:
        if c["institute_type"] == "NIT":
            assert c["quota"] == ("HS" if c["state"] == "Tamil Nadu" else "OS"), c
        else:
            assert c["quota"] in {"AI", "HS", "OS"}
            if c["quota"] == "HS":
                assert c["state"] == "Tamil Nadu"
    _assert_labels_match_ranks(body["colleges"], body["estimated_rank"])


def test_home_state_quota_rows_only_at_home(predictor):
    rows = predictor.predict(user_rank=60000, category="GEN", home_state="Karnataka", top_n=50)
    assert rows
    for r in rows:
        if r["quota"] == "HS":
            assert r["state"] == "Karnataka"
        if r["state"] == "Karnataka" and r["institute_type"] == "NIT":
            assert r["quota"] == "HS"


def test_hs_quota_without_home_state_keeps_old_behaviour(predictor):
    rows = predictor.predict(user_rank=20000, category="GEN", quota="Home State")
    assert rows and all(r["quota"] in {"HS", "AI"} for r in rows)


def test_special_domicile_quotas(predictor):
    goa = predictor.predict(user_rank=60000, category="GEN", home_state="Goa", institute_types=["NIT"], top_n=50)
    nit_goa = [r for r in goa if r["institute_short"] == "NIT Goa"]
    assert nit_goa and nit_goa[0]["quota"] == "GO"
    ladakh = predictor.predict(user_rank=200000, category="GEN", home_state="Ladakh", institute_types=["NIT"], top_n=50)
    srinagar = [r for r in ladakh if r["institute_short"] == "NIT Srinagar"]
    assert srinagar and srinagar[0]["quota"] == "LA"


@pytest.mark.parametrize(
    ("new", "old"),
    [("GEN", "General"), ("GEN", "OPEN"), ("GEN-EWS", "EWS"), ("OBC-NCL", "OBC")],
)
def test_website_and_old_category_codes_agree(predictor, new, old):
    assert predictor.predict(user_rank=15000, category=new, quota="OS") == predictor.predict(
        user_rank=15000, category=old, quota="OS"
    )


def test_category_rank_is_used_for_category_seats(client):
    body = _colleges(client, percentile=97.0, category="OBC-NCL", quota="OS", category_rank=9000, top_n=50)
    seat_types = {c["seat_type"] for c in body["colleges"]}
    assert "OBC-NCL" in seat_types
    _assert_labels_match_ranks(body["colleges"], body["estimated_rank"], category_rank=9000)


def test_female_pool_and_pwd(predictor):
    rows = predictor.predict(user_rank=15000, category="OBC-NCL (PwD)", quota="OS", pool="Female-Only", top_n=50)
    assert rows
    assert {r["gender"] for r in rows} <= {"Gender-Neutral", "Female-only"}
    neutral = predictor.predict(user_rank=15000, category="GEN", quota="OS", pool="Gender-Neutral")
    assert all(r["gender"] == "Gender-Neutral" for r in neutral)


def test_predictor_returns_nothing_when_no_rank_reaches(predictor):
    assert predictor.predict(user_rank=5_000_000, category="GEN", quota="OS", pool="Gender-Neutral") == []


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"category": "General", "quota": "All India", "pool": "Gender-Neutral"}, 422),
        ({"marks": 150, "percentile": 97, "category": "General", "quota": "All India", "pool": "Gender-Neutral"}, 422),
        ({"percentile": 101, "category": "General", "quota": "All India", "pool": "Gender-Neutral"}, 422),
        ({"marks": 150}, 422),
        ({"marks": 150, "category": "Martian"}, 400),
        ({"marks": 150, "category": "GEN", "home_state": "Atlantis"}, 400),
        ({"marks": 150, "category": "GEN", "quota": "XX"}, 400),
        ({"marks": 150, "category": "GEN", "year": 2001}, 400),
        ({"marks": 150, "category": "GEN", "institute_types": ["IIT"]}, 422),
    ],
)
def test_predict_colleges_rejects_bad_requests(client, payload, status):
    assert client.post("/api/v1/jee-main/predict-colleges", json=payload).status_code == status
