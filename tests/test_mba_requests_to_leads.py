"""Lead audit B8: an MBA app counsellor request also reaches the callers' Leads list."""

from __future__ import annotations

import json
import urllib.request

from api.mba import lead_capture


def test_payload_is_an_mba_lead_with_the_request_in_the_remark():
    body = lead_capture.lead_payload(
        phone="7000000001", name="Asha Rao Patil", email="asha@example.com",
        topic_label="Shortlisting colleges", preferred_time="Evenings", note="  92 percentile,\n  want Pune ",
        slug="iims-pune")
    assert body == {
        "phoneNumber": "7000000001",
        "firstName": "Asha",
        "lastName": "Rao Patil",
        "email": "asha@example.com",
        "source": "mba_app",
        "interestedCourseName": "MBA",
        "remarks": "MBA app: counsellor request (Shortlisting colleges). Preferred time: Evenings. "
                   "College: iims-pune. Note: 92 percentile, want Pune",
    }


def test_no_phone_no_lead_and_long_notes_are_cut():
    assert lead_capture.lead_payload(phone=None, name="A", email=None, topic_label="x", preferred_time=None,
                                     note=None, slug=None) is None
    body = lead_capture.lead_payload(phone="7000000001", name=None, email=None, topic_label="x",
                                     preferred_time=None, note="y" * 1000, slug=None)
    assert "firstName" not in body
    assert body["remarks"].endswith("...")
    assert len(body["remarks"]) < 400


def test_send_posts_json_and_never_raises(monkeypatch):
    monkeypatch.setenv("LEADS_CAPTURE_URL", "https://backend.test/api/leads/captureLead")
    sent = {}

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(request, timeout):
        sent["url"], sent["body"], sent["timeout"] = request.full_url, json.loads(request.data), timeout
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    assert lead_capture.send_to_leads({"phoneNumber": "7000000001"}) is True
    assert sent == {"url": "https://backend.test/api/leads/captureLead", "body": {"phoneNumber": "7000000001"},
                    "timeout": lead_capture.TIMEOUT_SECONDS}

    def broken(request, timeout):
        raise TimeoutError("slow backend")

    monkeypatch.setattr(urllib.request, "urlopen", broken)
    assert lead_capture.send_to_leads({"phoneNumber": "7000000001"}) is False


def test_disabled_without_a_url(monkeypatch):
    monkeypatch.setenv("LEADS_CAPTURE_URL", "")
    assert lead_capture.send_to_leads({"phoneNumber": "7000000001"}) is False


def test_a_new_request_is_sent_to_leads_and_saved_even_if_that_fails(api, monkeypatch):
    calls = []
    monkeypatch.setattr(lead_capture, "send_to_leads", lambda body: calls.append(body) or False)
    res = api.post("/api/v1/mba/me/counsellor-requests", json={"topic": "applications", "note": "Need help with SOP"})
    assert res.status_code == 201, res.text
    assert len(calls) == 1
    assert calls[0]["phoneNumber"] == "7000000001"
    assert calls[0]["interestedCourseName"] == "MBA"
    assert "Applications & documents" in calls[0]["remarks"]
    assert "Need help with SOP" in calls[0]["remarks"]
