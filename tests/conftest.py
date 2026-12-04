"""Shared fixtures: an in-memory database and a signed-in MBA student (see tests/fakes.py)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from api.auth import CurrentUser
from api.db import get_db
from api.main import app
from api.mba.deps import student

from .fakes import fake_db

USER = CurrentUser(user_id="u1", phone_number="7000000001", role="mbaStudent")


@pytest.fixture(autouse=True)
def _no_live_lead_capture(monkeypatch):
    """Tests never post to the real Leads endpoint (api/mba/lead_capture.py)."""
    monkeypatch.setenv("LEADS_CAPTURE_URL", "")


@pytest.fixture
def db():
    safe, client = fake_db()
    app.dependency_overrides[get_db] = lambda: safe
    app.dependency_overrides[student] = lambda: USER
    yield client
    app.dependency_overrides.clear()


@pytest.fixture
def api(db):
    return TestClient(app)


def at(day: str, hour: int = 6) -> datetime:
    """A UTC moment on ``day`` (06:00 UTC = 11:30 India time, safely inside the same India-time day)."""
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=timezone.utc)
