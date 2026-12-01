"""Live interview: panel seats, camera numbers and the detailed report (no network, no Firestore)."""
import json

import pytest

from api.mba import live_interview as li
from api.mba.live_interview_models import LiveInterview, Presence

CAM = {"durationSeconds": 60, "samples": 240, "faceVisiblePct": 96, "eyeContactPct": 72,
       "lookAwayCount": 3, "smilePct": 18, "steadiness": 81}
VOICE = {"durationSeconds": 60, "wordsPerMinute": 140, "pace": "steady", "fillerCount": 4, "fillers": {"um": 4}, "notes": []}


def turn(qtype="work", answer="I led a team of four to cut delivery time by 20 percent at my firm.", **extra):
    return {"question": "Tell us about your work.", "questionType": qtype, "askedAt": "t", "answerText": answer,
            "mode": "voice" if "delivery" in extra else "text", "answeredAt": "t", **extra}


REPORT = {
    "scores": {"structure": 4, "clarity": 4, "relevance": 5, "completeness": 3}, "band": "almost",
    "summary": "You gave clear, specific answers.", "strengths": ["Specific numbers"],
    "mistakes": ["In A2 you said 'many things' without examples."], "improvements": ["Add one example per claim."],
    "communication": {"score": 4, "notes": ["Steady pace."]}, "knowledge": {"score": 3, "notes": ["Thin on finance basics."]},
    "bodyLanguage": {"score": 4, "notes": ["Good eye contact."]}, "nextSteps": ["Record two answers daily."],
    "lastAnswer": {"scores": {"structure": 4, "clarity": 4, "relevance": 4, "completeness": 4}, "note": "Good close."},
}


def test_panel_seat_follows_question_area():
    assert li._turn_out(turn("academics"), 1)["askedBy"] == "academic"
    assert li._turn_out(turn("work"), 1)["askedBy"] == "industry"
    assert li._turn_out(turn("stress"), 1)["askedBy"] == "chair"
    assert li._turn_out(turn("unknown-type"), 1)["askedBy"] == "chair"


def test_panel_prompt_describes_the_three_seats_the_product_shows():
    assert "three-member interview panel" in li.PANEL_SYSTEM
    assert "two-member" not in li.PANEL_SYSTEM
    assert set(li.PANELIST_FOR.values()) == {"chair", "academic", "industry"}
    for seat in ("chair", "academic member", "industry member"):
        assert seat in li.PANEL_SYSTEM


def test_presence_is_validated_and_kept_on_the_turn():
    out = li._turn_out(turn(presence=CAM), 1)
    assert out["presence"] == CAM
    assert li._turn_out(turn(presence={"eyeContactPct": 500}), 1)["presence"] is None  # damaged record: dropped
    with pytest.raises(ValueError):
        Presence.model_validate({**CAM, "eyeContactPct": 101})


def test_report_parses_every_section_and_scores_out_of_100():
    parsed = li.parse_report(json.dumps(REPORT))
    parsed.pop("lastAnswer")
    report = li.finished_report(parsed, [turn(presence=CAM, delivery=VOICE), turn("academics", presence=CAM)])
    out = li._report_out(report)
    assert out["mistakes"] and out["nextSteps"]
    assert out["communication"] == {"score": 4, "notes": ["Steady pace."]}
    assert out["knowledge"]["score"] == 3 and out["bodyLanguage"]["score"] == 4
    # (4+4+5+3 + 4 + 3 + 4) / 7 * 20
    assert out["score100"] == round((4 + 4 + 5 + 3 + 4 + 3 + 4) / 7 * 20)
    assert out["camera"] == {"answers": 2, "faceVisiblePct": 96, "eyeContactPct": 72, "lookAwaysPerMinute": 3.0,
                             "smilePct": 18, "steadiness": 81}
    assert out["voice"] == {"answers": 1, "wordsPerMinute": 140, "fillerCount": 4}
    LiveInterview.model_validate(li.interview_out("x", {"status": "completed", "profile": {}, "totalQuestions": 2,
                                                         "turns": [turn(presence=CAM)], "report": report}))


def test_no_camera_means_no_body_language_even_if_the_model_writes_some():
    parsed = li.parse_report(json.dumps(REPORT))
    parsed.pop("lastAnswer")
    report = li._report_out(li.finished_report(parsed, [turn(), turn("academics")]))
    assert report["bodyLanguage"] is None and report["camera"] is None
    assert report["score100"] == round((4 + 4 + 5 + 3 + 4 + 3) / 6 * 20)


def test_report_prompt_carries_measurements_or_says_there_are_none():
    with_cam = li.build_report_messages({}, [turn(presence=CAM, delivery=VOICE)])[1]["content"]
    assert "looking toward the screen 72%" in with_cam and "140 words/min" in with_cam
    without = li.build_report_messages({}, [turn()])[1]["content"]
    assert "bodyLanguage must be null" in without


def test_old_reports_still_render():
    old = {"scores": REPORT["scores"], "band": "almost", "summary": "s", "strengths": ["a"], "improvements": ["b"],
           "fallback": False}
    out = li._report_out(old)
    assert out["score100"] == round((4 + 4 + 5 + 3) / 4 * 20)
    assert out["mistakes"] == [] and out["communication"] is None and out["camera"] is None
    assert li._report_out(li.finished_report(None, []))["fallback"] is True
