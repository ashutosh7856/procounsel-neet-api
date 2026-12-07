"""Seed an answer key (mbaAnswerKeys/<id>) from a JSON file kept OUTSIDE git.

    .venv/bin/python -m scripts.mba.seed_answer_key --file D:/ProCounsel_v2/backups/answer-keys/cat-2026.json --dry-run
    .venv/bin/python -m scripts.mba.seed_answer_key --file D:/ProCounsel_v2/backups/answer-keys/cat-2026.json

File format (the website's question ids, e.g. "s1-qa-07", must match src/content/cat2026AnswerKey.ts):

    { "id": "cat-2026", "exam": "CAT", "updated": "2026-12-07",
      "answers": { "<questionId>": { "answer": "...", "solution": "..." } } }

Never commit the file: this repository and the website's are public, and the answers are for logged-in
students only (GET /api/v1/mba/answer-keys/<id>). The script validates every entry, then overwrites the
document, so re-running is idempotent. Served copies refresh within answer_keys.CACHE_SECONDS.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from api.mba.answer_keys import COLLECTION, KEY_ID_RE, MAX_TEXT, QUESTION_ID_RE


def problems(doc: dict[str, Any]) -> list[str]:
    out = []
    if not isinstance(doc.get("id"), str) or not KEY_ID_RE.match(doc["id"]):
        out.append("id must be lowercase letters, digits and dashes, e.g. cat-2026")
    if not isinstance(doc.get("exam"), str) or not doc["exam"].strip():
        out.append("exam is required, e.g. CAT")
    updated = doc.get("updated")
    try:
        datetime.strptime(str(updated), "%Y-%m-%d")
    except ValueError:
        out.append("updated must be a date, YYYY-MM-DD")
    answers = doc.get("answers")
    if not isinstance(answers, dict) or not answers:
        return [*out, "answers must be a non-empty object keyed by question id"]
    for qid, item in answers.items():
        if not QUESTION_ID_RE.match(qid):
            out.append(f"{qid!r}: not a valid question id")
            continue
        for field in ("answer", "solution"):
            value = item.get(field) if isinstance(item, dict) else None
            if not isinstance(value, str) or not value.strip():
                out.append(f"{qid}: {field} is missing")
            elif len(value) > MAX_TEXT:
                out.append(f"{qid}: {field} is longer than {MAX_TEXT} characters")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed mbaAnswerKeys/<id> from a JSON file kept outside git.")
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true", help="validate only; write nothing")
    args = parser.parse_args(argv)

    doc = json.loads(args.file.read_text(encoding="utf-8"))
    found = problems(doc)
    if found:
        print("Not written:\n  " + "\n  ".join(found), file=sys.stderr)
        return 1
    key_id = doc["id"]
    print(f"{key_id}: {len(doc['answers'])} answers, exam {doc['exam']}, updated {doc['updated']}")
    if args.dry_run:
        print("Dry run: nothing written.")
        return 0

    from api.db import get_db
    from api.db.firebase import DB_TIMEOUT

    body = {
        "exam": doc["exam"].strip(),
        "updated": doc["updated"],
        "answers": {qid: {"answer": a["answer"].strip(), "solution": a["solution"].strip()} for qid, a in doc["answers"].items()},
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }
    get_db().collection(COLLECTION).document(key_id).set(body, timeout=DB_TIMEOUT)
    print(f"Wrote {COLLECTION}/{key_id}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
