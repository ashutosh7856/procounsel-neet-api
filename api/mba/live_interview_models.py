"""Pydantic models for the live AI mock interview — contract: docs/mba-api.md "Live AI interview"."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .gdpi_models import Background, Delivery, FeedbackScores

LiveStatus = Literal["in_progress", "completed"]
Band = Literal["ready", "almost", "needs_work"]


class LiveInterviewInput(BaseModel):
    """What the candidate tells the panel up front. Only used to tailor the questions."""

    background: Background | None = None
    workMonths: int = Field(default=0, ge=0, le=240)
    target: str | None = Field(default=None, max_length=120)  # e.g. "IIM, finance"
    about: str | None = Field(default=None, max_length=1500)  # a few lines about themselves
    questions: int = Field(default=7, ge=4, le=10)

    model_config = {"extra": "forbid"}


class Presence(BaseModel):
    """Camera on: body-language numbers for one answer, measured by face tracking on the candidate's own device.

    No video or image ever leaves the device; only these aggregates are sent and stored.
    """

    durationSeconds: int = Field(ge=0, le=1800)
    samples: int = Field(ge=0, le=100_000)
    faceVisiblePct: int = Field(ge=0, le=100)  # share of samples with a face in frame
    eyeContactPct: int = Field(ge=0, le=100)  # of those, looking toward the screen/camera
    lookAwayCount: int = Field(ge=0, le=500)  # glances away lasting over ~1.5 s
    smilePct: int = Field(ge=0, le=100)
    steadiness: int = Field(ge=0, le=100)  # 100 = head held still, low = a lot of movement

    model_config = {"extra": "forbid"}


class LiveAnswerInput(BaseModel):
    answerText: str = Field(min_length=1, max_length=4000)
    presence: Presence | None = None

    model_config = {"extra": "forbid"}


Panelist = Literal["chair", "academic", "industry"]


class LiveTurn(BaseModel):
    number: int
    question: str
    questionType: str
    askedBy: Panelist  # which panel member asks it (from the question's area)
    askedAt: str
    answerText: str | None
    mode: Literal["text", "voice"] | None
    delivery: Delivery | None
    presence: Presence | None  # camera answers only
    scores: FeedbackScores | None  # filled when the answer is in
    note: str | None  # one-line coaching note, shown in the report
    answeredAt: str | None


class ReportSection(BaseModel):
    score: int | None = Field(default=None, ge=1, le=5)
    notes: list[str] = []


class VoiceSummary(BaseModel):
    """Across the spoken answers."""

    answers: int
    wordsPerMinute: int
    fillerCount: int


class CameraSummary(BaseModel):
    """Across the answers given with the camera on (averages of the per-answer numbers)."""

    answers: int
    faceVisiblePct: int
    eyeContactPct: int
    lookAwaysPerMinute: float
    smilePct: int
    steadiness: int


class LiveReport(BaseModel):
    overall: float | None
    score100: int | None = None  # every 1-5 score in the report, averaged, x 20
    scores: FeedbackScores | None
    band: Band | None
    summary: str
    strengths: list[str]
    improvements: list[str]
    mistakes: list[str] = []
    communication: ReportSection | None = None  # communication skills and confidence
    knowledge: ReportSection | None = None  # technical / domain knowledge and accuracy
    bodyLanguage: ReportSection | None = None  # only when the camera was on
    nextSteps: list[str] = []
    voice: VoiceSummary | None = None
    camera: CameraSummary | None = None
    fallback: bool


class LiveProfile(BaseModel):
    background: Background | None
    workMonths: int
    target: str | None


class LiveInterview(BaseModel):
    id: str
    status: LiveStatus
    profile: LiveProfile
    totalQuestions: int
    turns: list[LiveTurn]
    report: LiveReport | None
    startedAt: str
    completedAt: str | None


class LiveInterviewSummary(BaseModel):
    id: str
    status: LiveStatus
    answered: int
    totalQuestions: int
    overall: float | None
    startedAt: str
    completedAt: str | None


class LiveInterviewsResponse(BaseModel):
    interviews: list[LiveInterviewSummary]


class LiveTurnResponse(BaseModel):
    interview: LiveInterview
    remainingToday: int
