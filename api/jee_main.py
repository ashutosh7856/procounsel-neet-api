"""JEE Main rank and NIT college prediction, under /api/v1/jee-main.

Same request and response bodies as the chatbot backend's /jee-main/predict-rank
and /jee-main/predict-colleges, so the website can call this first and keep the
old service as a backup. Read-only: no database.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from .jee_main_predictor import JEEMainRankPredictor, NITCollegePredictor

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "data" / "reference" / "jee-main" / "josaa_nit_closing_ranks.csv"

router = APIRouter(prefix="/api/v1/jee-main", tags=["JEE Main"])

SHIFT_LEVEL_HELP = "very_difficult | difficult | moderate | easy"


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
    category: str
    quota: str
    pool: str

    @model_validator(mode="after")
    def marks_or_percentile(self) -> "CollegePredictionRequest":
        if self.marks is None and self.percentile is None:
            raise ValueError("Either marks or percentile must be provided")
        if self.marks is not None and self.percentile is not None:
            raise ValueError("Provide either marks or percentile, not both")
        return self


class PredictedCollege(BaseModel):
    institute_short: str
    program_name: list[str]
    closing_rank: int
    chance: str


class CollegePredictionResponse(BaseModel):
    estimated_rank: int
    colleges: list[PredictedCollege]


_rank_predictor = JEEMainRankPredictor()


@lru_cache(maxsize=1)
def get_college_predictor() -> NITCollegePredictor:
    return NITCollegePredictor(str(CSV_PATH))


@router.get("/health")
def jee_main_health() -> dict[str, Any]:
    return {
        "status": "ok",
        "rows_loaded": len(get_college_predictor().df),
        "source": str(CSV_PATH.relative_to(ROOT)),
    }


@router.post("/predict-rank", response_model=RankPredictionResponse, summary="Estimate a JEE Main rank from marks")
def predict_rank(payload: RankPredictionRequest) -> dict[str, Any]:
    try:
        return _rank_predictor.predict(marks=payload.marks, shift_level=payload.shift_level)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/predict-colleges", response_model=CollegePredictionResponse, summary="NITs a JEE Main score can reach")
def predict_colleges(payload: CollegePredictionRequest) -> dict[str, Any]:
    predictor = get_college_predictor()
    if payload.marks is not None:
        try:
            estimated_rank = _rank_predictor.predict(marks=payload.marks, shift_level=payload.shift_level)["estimated_rank"]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        estimated_rank = predictor.percentile_to_rank(float(payload.percentile))  # type: ignore[arg-type]

    colleges = predictor.predict(
        user_rank=estimated_rank,
        category=payload.category,
        quota=payload.quota,
        pool=payload.pool,
    )
    return {"estimated_rank": estimated_rank, "colleges": colleges}
