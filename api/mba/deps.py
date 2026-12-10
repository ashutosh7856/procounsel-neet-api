"""Shared dependencies for the MBA routes."""

from __future__ import annotations

from fastapi import HTTPException, status

from api.auth import CurrentUser, require_roles

# Every 🔒 endpoint in docs/mba-api.md: a logged-in user whose role is mbaStudent.
student = require_roles("mbaStudent")

# Free mocks of these exams are open to every logged-in student (role "user": JEE, NEET and other aspirants),
# through the test and attempt endpoints only. Everything else stays mbaStudent-only.
OPEN_EXAM_IDS = frozenset({"jee-main", "neet-ug"})

# The test/attempt endpoints: an mbaStudent (any exam) or a user (OPEN_EXAM_IDS only, see ensure_exam_access).
test_taker = require_roles("mbaStudent", "user")


def can_take(user: CurrentUser, exam_id: str | None) -> bool:
    return user.role == "mbaStudent" or (exam_id or "cat") in OPEN_EXAM_IDS


def ensure_exam_access(user: CurrentUser, exam_id: str | None) -> None:
    if not can_take(user, exam_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This account's role cannot access this resource.")
