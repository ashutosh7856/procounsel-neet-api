"""CAT score from a response sheet link: parsing, marking, URL safety and the endpoint.

The sheet below is synthetic but copies the exact markup of a real CAT 2026 response sheet
(cdn.digialm.com): section labels, question panels, ``rightAns``/``wrngAns`` option cells
with tick/cross images, "Possible Answer" for TITA, and the right-hand menu table.
"""

from __future__ import annotations

import urllib.error

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.mba import response_sheet as rs

NAME = "Test Candidate Name"


def mcq(qid: str, key: list[int], chosen: str, n_opts: int = 4) -> str:
    rows = "".join(
        f'<tr><td></td><td class="{"rightAns" if i in key else "wrngAns"}" style="height: 25px;text-align: left;">'
        f'<img src="https://cdn3.digialm.com//per/g28/pub/2083/touchstone/{"tick" if i in key else "cross"}.png" />'
        f"{i}. <span>Option text {i}</span></td></tr>"
        for i in range(1, n_opts + 1)
    )
    status = "Not Answered" if chosen.strip() == "--" else "Answered"
    return (
        '<div class="question-pnl" style="page-break-inside: avoid;"><table class="questionPnlTbl"><tr><td class="rw">'
        '<table class="questionRowTbl"><tr><tr><td class="bold">Q.1</td><td class="bold"><div>Question text</div></td></tr>'
        f'<tr><tr><td align="center" class="bold">Ans</td></tr>{rows}</tr></table>'
        '<table class="menu-tbl"><tr><td align="right">Question Type :</td><td class="bold" >MCQ</td></tr>'
        f'<tr><td align="right">Question ID :</td><td class="bold">{qid}</td></tr>'
        f'<tr><td align="right">Status :</td><td class="bold">{status}</td></tr>'
        f'<td align="right">Chosen Option :</td><td class="bold">{chosen}</td></table></td></tr></table></div>'
    )


def tita(qid: str, possible: str | None, given: str, answer_type: str = "Equal") -> str:
    key = f'<tr><td></td><td class="rightAns">Possible Answer: {possible}</td></tr>' if possible is not None else ""
    status = "Not Answered" if given.strip() == "--" else "Answered"
    return (
        '<div class="question-pnl" style="page-break-inside: avoid;"><table class="questionPnlTbl"><tr><td class="rw">'
        '<table class="questionRowTbl"><tr><tr><td class="bold">Q.2</td><td class="bold">Question text</td></tr>'
        '<tr><tr><td></td><td>Case Sensitivity: No</td></tr>'
        f'<tr><td></td><td>Answer Type: {answer_type}</td></tr>{key}'
        f'<td width="10%" align="right">Given Answer :</td><td class="bold" style="word-break: break-word;">{given}</td></tr></table>'
        '<table class="menu-tbl"><tr><td align="right">Question Type :</td><td class="bold" >SA</td></tr>'
        f'<tr><td align="right">Question ID :</td><td class="bold">{qid}</td></tr>'
        f'<tr><td align="right">Status :</td><td class="bold">{status}</td></tr></table></td></tr></table></div>'
    )


def section(name: str, *questions: str) -> str:
    return f'<div class="section-cntnr"><div class="section-lbl"><span class="bold">Section :&nbsp;  {name}</span></div>{"".join(questions)}</div>'


def sheet(*sections: str) -> str:
    return (
        '<html><body><div class="main-info-pnl"><table><tr><td>Candidate Name</td><td>'
        f"{NAME}</td></tr><tr><td>Application No</td><td>1234567</td></tr></table></div>"
        + "".join(sections)
        + "</body></html>"
    )


SAMPLE = sheet(
    section(
        "VARC",
        mcq("1", [2], "2"),  # correct +3
        mcq("2", [1], "4"),  # wrong -1
        mcq("3", [3], " -- "),  # unattempted 0
        tita("4", "4231", "4231"),  # correct +3
        tita("5", "2431", "1423"),  # wrong 0
    ),
    section(
        "DILR",
        tita("6", "7", "07"),  # numeric equality: correct
        tita("7", "12", " -- "),  # unattempted
        mcq("8", [1, 3], "3"),  # two keys (bonus): correct
        mcq("9", [], "2"),  # no key (dropped): not scored
    ),
    section(
        "QA",
        tita("10", "1.5 to 2.5", "2", answer_type="Range"),  # in range: correct
        tita("11", "1.5 to 2.5", "3", answer_type="Range"),  # out of range: wrong
        tita("12", None, "5"),  # no key: not scored
        mcq("13", [4], "1"),  # wrong -1
    ),
)


def by_id(score: rs.SheetScore, sid: str) -> rs.SectionScore:
    return next(s for s in score.sections if s.id == sid)


def test_marking_follows_the_official_scheme():
    score = rs.score_sheet(rs.parse_sheet(SAMPLE))
    varc, dilr, qa = by_id(score, "VARC"), by_id(score, "DILR"), by_id(score, "QA")
    assert (varc.correct, varc.wrong, varc.unattempted, varc.score) == (2, 2, 1, 3 - 1 + 3 + 0)
    assert varc.mcq.model_dump() == {"correct": 1, "wrong": 1, "unattempted": 1}
    assert varc.tita.model_dump() == {"correct": 1, "wrong": 1, "unattempted": 0}
    assert (dilr.correct, dilr.wrong, dilr.unattempted, dilr.noKey, dilr.score) == (2, 0, 1, 1, 6)
    assert (qa.correct, qa.wrong, qa.noKey, qa.score) == (1, 2, 1, 3 + 0 - 1)
    assert score.total.score == varc.score + dilr.score + qa.score == 13
    assert score.total.attempted == score.total.correct + score.total.wrong
    # Dropped questions do not count towards the maximum either.
    assert dilr.maxScore == 3 * 3 and qa.maxScore == 3 * 3
    assert score.notes and "no answer key" in score.notes[0]


def test_question_rows_carry_the_response_and_the_key():
    qs = rs.parse_sheet(SAMPLE)
    assert [q.section for q in qs][:5] == ["VARC"] * 5
    first = qs[0]
    assert (first.type, first.response, first.key, first.status, first.marks) == ("MCQ", "2", "2", "correct", 3)
    unanswered = qs[2]
    assert (unanswered.response, unanswered.status, unanswered.marks) == (None, "unattempted", 0)
    two_keys = next(q for q in qs if q.questionId == "8")
    assert two_keys.key == "1, 3" and two_keys.status == "correct"


def test_the_candidate_panel_is_never_read():
    score = rs.score_sheet(rs.parse_sheet(SAMPLE))
    dumped = score.model_dump_json()
    assert NAME not in dumped and "1234567" not in dumped


@pytest.mark.parametrize(
    "given,possible,kind,ok",
    [
        ("4231", "4231", "Equal", True),
        ("07", "7", "Equal", True),
        ("7.0", "7", "Equal", True),
        ("4213", "4231", "Equal", False),
        ("abc", "ABC", "Equal", True),  # case-insensitive sheet
        ("12", "11, 12", "Equal", True),  # more than one accepted answer
        ("2", "1.5 to 2.5", "Range", True),
        ("2.6", "1.5 to 2.5", "Range", False),
        ("x", "1.5 to 2.5", "Range", False),
    ],
)
def test_tita_matching(given, possible, kind, ok):
    assert rs._tita_matches(given, possible, kind, case_sensitive=False) is ok


def test_not_a_cat_sheet():
    with pytest.raises(ValueError):
        rs.parse_sheet("<html><body>Hello</body></html>")


@pytest.mark.parametrize(
    "raw,expected",
    [
        (
            "https://cdn.digialm.com//per/g06/pub/32842/touchstone/AssessmentQPHTMLMode1//x/y/z.html#",
            "https://cdn.digialm.com//per/g06/pub/32842/touchstone/AssessmentQPHTMLMode1//x/y/z.html",
        ),
        ("http://cdn.digialm.com/a.html", "https://cdn.digialm.com/a.html"),
        ("  https://g06.digialm.com/a.html?x=1  ", "https://g06.digialm.com/a.html?x=1"),
    ],
)
def test_accepted_links(raw, expected):
    assert rs.clean_sheet_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "https://evil.com/cdn.digialm.com/a.html",
        "https://cdn.digialm.com.evil.com/a.html",
        "https://digialm.com.evil.com/",
        "https://user:pass@cdn.digialm.com/a.html",
        "https://cdn.digialm.com:8443/a.html",
        "file:///etc/passwd",
        "ftp://cdn.digialm.com/a.html",
        "https://cdn.digialm.com/a b.html",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_refused_links(raw):
    with pytest.raises(ValueError):
        rs.clean_sheet_url(raw)


def test_redirects_to_another_host_are_refused():
    handler = rs._SameHostRedirects()
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(None, None, 302, "Found", {}, "https://evil.com/x")


# --- endpoint ---------------------------------------------------------------------------


@pytest.fixture
def client():
    return TestClient(app)


def test_endpoint_scores_a_sheet(client, monkeypatch):
    seen = []
    monkeypatch.setattr(rs, "fetch_sheet", lambda url: seen.append(url) or SAMPLE)
    res = client.post("/api/v1/mba/cat/response-sheet-score", json={"url": "https://cdn.digialm.com/x/y.html#"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total"]["score"] == 13
    assert [s["id"] for s in body["sections"]] == ["VARC", "DILR", "QA"]
    assert seen == ["https://cdn.digialm.com/x/y.html"]
    assert NAME not in res.text


def test_endpoint_refuses_other_sites_without_fetching(client, monkeypatch):
    monkeypatch.setattr(rs, "fetch_sheet", lambda url: pytest.fail("must not fetch"))
    res = client.post("/api/v1/mba/cat/response-sheet-score", json={"url": "https://example.com/sheet.html"})
    assert res.status_code == 422
    assert "not a CAT response sheet link" in res.json()["detail"]


def test_endpoint_explains_an_expired_link(client, monkeypatch):
    def gone(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(rs, "fetch_sheet", gone)
    res = client.post("/api/v1/mba/cat/response-sheet-score", json={"url": "https://cdn.digialm.com/x.html"})
    assert res.status_code == 422
    assert "expired" in res.json()["detail"]


def test_endpoint_rejects_a_page_that_is_not_a_sheet(client, monkeypatch):
    monkeypatch.setattr(rs, "fetch_sheet", lambda url: "<html>login page</html>")
    res = client.post("/api/v1/mba/cat/response-sheet-score", json={"url": "https://cdn.digialm.com/x.html"})
    assert res.status_code == 422
