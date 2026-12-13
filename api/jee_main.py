"""JEE Main rank and JoSAA college prediction (NITs, IIITs, GFTIs), under /api/v1/jee-main.

Request bodies stay compatible with the chatbot backend's /jee-main/predict-rank
and /jee-main/predict-colleges (the website keeps that service as a backup);
responses only add fields. Read-only: no database.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from .jee_main_predictor import JEEMainRankPredictor, JoSAACollegePredictor

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "data" / "reference" / "jee-main" / "josaa_orcr.csv"

router = APIRouter(prefix="/api/v1/jee-main", tags=["JEE Main"])

SHIFT_LEVEL_HELP = "very_difficult | difficult | moderate | easy"
CATEGORY_HELP = "GEN | OBC-NCL | GEN-EWS | SC | ST (also General, OPEN, OBC, EWS; add ' (PwD)' or '-PwD' for PwD seats)"
QUOTA_HELP = "OS | HS | AI (also 'All India', 'Home State', GO, JK, LA). Ignored when home_state is given."
POOL_HELP = "Gender-Neutral | Female-Only"


class RankPredictionRequest(BaseModel):
    marks: float = Field(..., ge=0, le=300)
    shift_level: str = Field(default="moderate", description=SHIFT_LEVEL_HELP)


class RankPredictionResponse(BaseModel):
    marks: float
    shift_level: str
    percentile_range: tuple[float, float]
    estimated_rank: int
    rank_range: tuple[int, int]
    confidence: str


class CollegePredictionRequest(BaseModel):
    marks: float | None = Field(None, ge=0, le=300)
    percentile: float | None = Field(None, ge=0, le=100)
    shift_level: str = Field(default="moderate", description=SHIFT_LEVEL_HELP)
    category: str = Field(..., description=CATEGORY_HELP)
    quota: str | None = Field(default=None, description=QUOTA_HELP)
    pool: str | None = Field(default="Gender-Neutral", description=POOL_HELP)
    home_state: str | None = Field(
        default=None,
        description="Candidate's state of eligibility (see GET /states). HS seats at institutes in it, OS elsewhere.",
    )
    category_rank: int | None = Field(
        default=None, ge=1, description="Category (or PwD) rank, compared with category seats' closing ranks."
    )
    institute_types: list[Literal["NIT", "IIIT", "GFTI"]] | None = Field(default=None, description="Default: all three")
    year: int | None = Field(default=None, description="JoSAA year; default the latest in the data")
    round: int | None = Field(default=None, ge=1, description="JoSAA round; default the year's last round")
    top_n: int = Field(default=30, ge=1, le=50)

    @model_validator(mode="after")
    def marks_or_percentile(self) -> "CollegePredictionRequest":
        if self.marks is None and self.percentile is None:
            raise ValueError("Either marks or percentile must be provided")
        if self.marks is not None and self.percentile is not None:
            raise ValueError("Provide either marks or percentile, not both")
        return self


class PredictedCollege(BaseModel):
    institute: str
    institute_short: str
    institute_type: str
    state: str
    program_name: list[str]
    closing_rank: int
    seat_type: str
    quota: str
    gender: str
    chance: str


class CollegePredictionResponse(BaseModel):
    estimated_rank: int
    year: int
    round: int
    home_state: str | None
    colleges: list[PredictedCollege]


class StatesResponse(BaseModel):
    states: list[str]


_rank_predictor = JEEMainRankPredictor()


@lru_cache(maxsize=1)
def get_college_predictor() -> JoSAACollegePredictor:
    return JoSAACollegePredictor(str(CSV_PATH))


@router.get("/health")
def jee_main_health() -> dict[str, Any]:
    predictor = get_college_predictor()
    return {
        "status": "ok",
        "rows_loaded": len(predictor.df),
        "source": str(CSV_PATH.relative_to(ROOT)),
        "year": predictor.latest_year,
        "round": predictor.latest_round,
        "rounds": {str(y): r for y, r in predictor.available_rounds().items()},
    }


@router.get("/states", response_model=StatesResponse, summary="States accepted as home_state")
def jee_main_states() -> dict[str, Any]:
    return {"states": get_college_predictor().states}


@router.post("/predict-rank", response_model=RankPredictionResponse, summary="Estimate a JEE Main rank from marks")
def predict_rank(payload: RankPredictionRequest) -> dict[str, Any]:
    try:
        return _rank_predictor.predict(marks=payload.marks, shift_level=payload.shift_level)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/predict-colleges",
    response_model=CollegePredictionResponse,
    summary="NITs, IIITs and GFTIs a JEE Main score can reach",
)
def predict_colleges(payload: CollegePredictionRequest) -> dict[str, Any]:
    predictor = get_college_predictor()
    if payload.marks is not None:
        try:
            estimated_rank = _rank_predictor.predict(marks=payload.marks, shift_level=payload.shift_level)["estimated_rank"]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        estimated_rank = predictor.percentile_to_rank(float(payload.percentile))  # type: ignore[arg-type]

    rounds = predictor.available_rounds()
    year = payload.year or predictor.latest_year
    if year not in rounds:
        raise HTTPException(status_code=400, detail=f"No JoSAA data for {year}; available: {sorted(rounds)}")
    round_no = payload.round or max(rounds[year])
    if round_no not in rounds[year]:
        raise HTTPException(status_code=400, detail=f"No round {round_no} for {year}; available: {rounds[year]}")

    try:
        home_state = predictor.match_state(payload.home_state)
        colleges = predictor.predict(
            user_rank=estimated_rank,
            category=payload.category,
            quota=payload.quota,
            pool=payload.pool,
            top_n=payload.top_n,
            home_state=home_state,
            category_rank=payload.category_rank,
            institute_types=payload.institute_types,
            year=year,
            round_no=round_no,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "estimated_rank": estimated_rank,
        "year": year,
        "round": round_no,
        "home_state": home_state,
        "colleges": colleges,
    }
