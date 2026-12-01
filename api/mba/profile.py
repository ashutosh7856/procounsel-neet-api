"""Onboarding profile: ``mbaProfiles/{userId}``.

Profile 2.0 (``MbaProfileDetails``): CAT result, academics, work experience, category, gender. ``PUT`` keeps
stored detail fields it is not sent (older clients send only the onboarding answers); ``PATCH`` changes only the
detail fields it is sent. ``candidate_profile`` is the one place other features read these from.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from api.auth import CurrentUser
from api.db import SafeFirestore, get_db

from .deps import student
from .models import PROFILE_DETAIL_FIELDS, MbaProfile, MbaProfileDetailsPatch, MbaProfileInput
from .store import PROFILES, get_doc, iso, occ_update, utcnow

router = APIRouter()


def load_profile(db: SafeFirestore, user_id: str) -> dict[str, Any] | None:
    data = get_doc(db, PROFILES, user_id)
    if not data:
        return None
    try:
        return MbaProfile.model_validate({**data, "userId": user_id}).model_dump()
    except Exception:  # noqa: BLE001 - unreadable profile == not onboarded
        return None


@router.get("/me/profile", response_model=MbaProfile)
def get_profile(user: CurrentUser = Depends(student), db: SafeFirestore = Depends(get_db)) -> dict[str, Any]:
    profile = load_profile(db, user.user_id)
    if profile is None:
        raise HTTPException(404, "MBA profile not found; onboarding is not complete.")
    return profile


@router.put("/me/profile", response_model=MbaProfile)
def put_profile(body: MbaProfileInput, user: CurrentUser = Depends(student), db: SafeFirestore = Depends(get_db)) -> dict[str, Any]:
    now = iso(utcnow())

    def mutate(current: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
        created = (current or {}).get("createdAt") if isinstance((current or {}).get("createdAt"), str) else now
        data = body.model_dump()
        for key in PROFILE_DETAIL_FIELDS:  # not sent: keep what is stored
            if key not in body.model_fields_set and current and key in current:
                data[key] = current[key]
        doc = {**data, "userId": user.user_id, "createdAt": created, "updatedAt": now}
        return doc, doc

    return occ_update(db, PROFILES, user.user_id, mutate)


@router.patch("/me/profile", response_model=MbaProfile)
def patch_profile(body: MbaProfileDetailsPatch, user: CurrentUser = Depends(student),
                  db: SafeFirestore = Depends(get_db)) -> dict[str, Any]:
    """Profile 2.0 fields only (CAT result, academics, work experience, category, gender, PwD)."""
    sent = body.model_dump(include=body.model_fields_set)
    if not sent:
        raise HTTPException(422, "Send at least one profile field.")
    now = iso(utcnow())

    def mutate(current: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        if current is None:
            raise HTTPException(404, "MBA profile not found; onboarding is not complete.")
        if all(current.get(k) == v for k, v in sent.items()):
            return None, current
        fields = {**sent, "updatedAt": now}
        return fields, {**current, **fields}

    occ_update(db, PROFILES, user.user_id, mutate)
    profile = load_profile(db, user.user_id)
    if profile is None:  # pragma: no cover - just written
        raise HTTPException(404, "MBA profile not found; onboarding is not complete.")
    return profile


def candidate_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    """The student's background as other features need it (a call predictor, interview prefill, counsellors).

    Field names match ``EligibilityInput`` for the percentiles (overall/varc/dilr/qa) and the profile for the rest;
    a missing value is ``None``. Mirrors ``candidateFromProfile`` in the website (src/lib/mbaCandidateProfile.ts).
    """
    p = profile or {}
    cat = p.get("catResult") if isinstance(p.get("catResult"), dict) else {}
    return {
        "overall": cat.get("overall"), "varc": cat.get("varc"), "dilr": cat.get("dilr"), "qa": cat.get("qa"),
        "catYear": cat.get("year"),
        **{k: p.get(k) for k in ("class10Percent", "class12Percent", "graduationPercent", "graduationDiscipline",
                                 "workExMonths", "category", "gender", "pwd")},
    }
