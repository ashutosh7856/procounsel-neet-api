"""Validate data/mba/composite/*.json (IIM shortlisting composite formulas).

    .venv/bin/python -m scripts.mba.validate_composite

Exits 1 and lists every problem when a file is missing a source or quote, a rule is malformed or out of
range, or an IIM in data/mba/programs/ has no composite file. See api/mba/composite_models.py.
"""

from __future__ import annotations

import sys

from api.mba.composite_models import load_policies, validate_all


def main() -> int:
    problems = validate_all()
    if problems:
        print(f"{len(problems)} problem(s) in data/mba/composite:")
        for p in problems:
            print(f"  - {p}")
        return 1
    policies = load_policies()
    by_status: dict[str, int] = {}
    for policy in policies.values():
        by_status[policy.status] = by_status.get(policy.status, 0) + 1
    summary = ", ".join(f"{n} {status}" for status, n in sorted(by_status.items()))
    print(f"data/mba/composite: {len(policies)} files OK ({summary}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
