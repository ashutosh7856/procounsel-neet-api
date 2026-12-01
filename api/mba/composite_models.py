"""IIM shortlisting (first-stage) composite-score policies: data/mba/composite/<slug>.json.

Each file encodes ONE institute's published formula for shortlisting candidates for WAT/GD/PI, exactly as
its official admission policy states it, with verbatim quotes for every weight and band (see
data/mba/SOURCES.md §7). The website bundles these files (scripts/generate-mba-snapshot.mjs) for the IIM
call predictor and the shortlisting-criteria pages; nothing here is served by the API yet.

Rules the validator enforces (``CompositePolicy`` + ``validate_policy``):
- every policy cites an official source with at least one verbatim quote;
- ``published`` means the policy for ``CURRENT_POLICY_BATCH``; ``previous_policy`` an older batch;
  ``not_published`` has no parts and says why;
- a component is ``computable`` only when its rule can be evaluated from what a student knows, and an
  ``unknown`` rule is never computable;
- every computable rule stays within [0, maxPoints], bands do not overlap, and part maxima add up.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

COMPOSITE_DIR = Path(__file__).resolve().parents[2] / "data" / "mba" / "composite"
PROGRAMS_DIR = Path(__file__).resolve().parents[2] / "data" / "mba" / "programs"

# The batch admitted through CAT 2026. Bump together with the website's copy when CAT 2027 policies appear.
CURRENT_POLICY_BATCH = "2027-29"

Input = Literal[
    "catOverall", "catVarc", "catDilr", "catQa",
    "catScaledOverall", "catScaledVarc", "catScaledDilr", "catScaledQa",
    "class10", "class12", "graduation", "workexMonths", "gender", "discipline", "class12Stream",
    "category", "postGraduation", "other",
]
GENDERS = ("male", "female", "transgender")
DISCIPLINES = ("engineering", "non-engineering")
EPS = 1e-6


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LinearRule(Strict):
    type: Literal["linear"]
    factor: float = Field(gt=0)
    cap: float | None = None


class Band(Strict):
    gt: float | None = None
    gte: float | None = None
    lt: float | None = None
    lte: float | None = None
    points: float | None = None
    slope: float | None = None
    intercept: float | None = None

    @model_validator(mode="after")
    def _shape(self) -> "Band":
        if self.gt is not None and self.gte is not None:
            raise ValueError("a band has at most one lower bound (gt or gte)")
        if self.lt is not None and self.lte is not None:
            raise ValueError("a band has at most one upper bound (lt or lte)")
        linear = self.slope is not None or self.intercept is not None
        if linear and (self.slope is None or self.intercept is None):
            raise ValueError("a linear band needs both slope and intercept")
        if linear == (self.points is not None):
            raise ValueError("a band has either fixed points or slope+intercept")
        lo, hi = self.lower(), self.upper()
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(f"band lower bound {lo} is above its upper bound {hi}")
        return self

    def lower(self) -> float | None:
        return self.gt if self.gt is not None else self.gte

    def upper(self) -> float | None:
        return self.lt if self.lt is not None else self.lte

    def contains(self, x: float) -> bool:
        if self.gt is not None and not x > self.gt:
            return False
        if self.gte is not None and not x >= self.gte:
            return False
        if self.lt is not None and not x < self.lt:
            return False
        if self.lte is not None and not x <= self.lte:
            return False
        return True

    def value(self, x: float) -> float:
        return self.points if self.points is not None else self.slope * x + self.intercept  # type: ignore[operator]


class BandsRule(Strict):
    type: Literal["bands"]
    bands: list[Band] = Field(min_length=1)

    @model_validator(mode="after")
    def _no_overlap(self) -> "BandsRule":
        def key(b: Band) -> float:
            lo = b.lower()
            return -math.inf if lo is None else lo

        ordered = sorted(self.bands, key=key)
        for a, b in zip(ordered, ordered[1:]):
            a_hi, b_lo = a.upper(), b.lower()
            if a_hi is None or b_lo is None:
                raise ValueError("only the first band may be open below and only the last open above")
            touching = a_hi == b_lo and (a.lte is not None and b.gte is not None)
            if a_hi > b_lo or touching:
                raise ValueError(f"bands overlap around {a_hi}")
        return self


class CategoricalRule(Strict):
    type: Literal["categorical"]
    map: dict[str, float] = Field(min_length=1)


class SameAsRule(Strict):
    type: Literal["sameAs"]
    component: str = Field(min_length=1)


class UnknownRule(Strict):
    type: Literal["unknown"]
    reason: str = Field(min_length=10)


class ByGroupRule(Strict):
    type: Literal["byGroup"]
    groupInput: Input
    groups: dict[str, Annotated[Union[LinearRule, BandsRule, CategoricalRule], Field(discriminator="type")]]


Rule = Annotated[
    Union[LinearRule, BandsRule, CategoricalRule, SameAsRule, UnknownRule, ByGroupRule], Field(discriminator="type")
]


class Component(Strict):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    input: Input
    maxPoints: float | None = Field(default=None, gt=0)
    rule: Rule
    computable: bool
    note: str | None = None


class Part(Strict):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    weight: float = Field(gt=0)
    maxRaw: float | None = Field(default=None, gt=0)
    poolNormalisation: str | None = None
    combine: Literal["sum", "oneOf"] = "sum"
    components: list[Component] = Field(min_length=1)


class CompositeSource(Strict):
    kind: Literal["official"]
    title: str = Field(min_length=1)
    url: str = Field(pattern=r"^https?://")
    year: int | None = None
    retrievedAt: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    quotes: list[Annotated[str, Field(min_length=8)]] = Field(min_length=1)


class WorkedExample(Strict):
    inputs: dict[str, Any]
    expected: dict[str, float]
    quote: str = Field(min_length=8)


class CompositePolicy(Strict):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,60}$")
    shortName: str = Field(min_length=1)
    policyBatch: str = Field(pattern=r"^\d{4}-\d{2}$")
    catYear: int = Field(ge=2020, le=2100)
    stage: Literal["shortlisting"]
    stageLabel: str = Field(min_length=1)
    status: Literal["published", "previous_policy", "not_published"]
    statusReason: str | None = None
    commonProcess: str | None = None
    formulaSummary: str = Field(min_length=20)
    parts: list[Part]
    poolNormalisation: str | None = None
    workedExample: WorkedExample | None = None
    conflicts: list[str] = Field(default_factory=list)
    source: CompositeSource
    extraSources: list[CompositeSource] = Field(default_factory=list)


# ---------------------------------------------------------------- evaluation
def rule_points(policy: CompositePolicy, component: Component, value: Any, group: Any = None) -> float | None:
    """Points for one component, or None when the rule cannot score this value (gap, unknown, missing)."""
    rule: Any = component.rule
    if isinstance(rule, SameAsRule):
        target = next(c for p in policy.parts for c in p.components if c.id == rule.component)
        rule = target.rule
    if isinstance(rule, ByGroupRule):
        rule = rule.groups.get(group) if group is not None else None
    if rule is None or isinstance(rule, UnknownRule) or value is None:
        return None
    if isinstance(rule, LinearRule):
        pts = rule.factor * float(value)
        return min(pts, rule.cap) if rule.cap is not None else pts
    if isinstance(rule, BandsRule):
        band = next((b for b in rule.bands if b.contains(float(value))), None)
        return None if band is None else band.value(float(value))
    if isinstance(rule, CategoricalRule):
        return rule.map.get(str(value))
    return None


def _probe_values(rule: Any) -> list[float]:
    if isinstance(rule, LinearRule):
        return [0.0, 100.0]
    if isinstance(rule, BandsRule):
        xs: list[float] = []
        for b in rule.bands:
            for bound in (b.gt, b.gte, b.lt, b.lte):
                if bound is not None:
                    xs += [bound - 0.01, bound, bound + 0.01]
        return [x for x in xs if 0 <= x <= 600] + [0.0, 100.0]
    return []


def validate_policy(policy: CompositePolicy, *, program_slugs: set[str] | None = None) -> list[str]:
    """Cross-field checks the models cannot express. Returns a list of problems (empty = valid)."""
    problems: list[str] = []
    where = policy.slug
    if policy.status == "published" and policy.policyBatch != CURRENT_POLICY_BATCH:
        problems.append(f"{where}: published policies must be for {CURRENT_POLICY_BATCH}")
    if policy.status != "published" and policy.policyBatch >= CURRENT_POLICY_BATCH:
        problems.append(f"{where}: status {policy.status} but policyBatch {policy.policyBatch} is current")
    if policy.status != "published" and not (policy.statusReason and len(policy.statusReason) >= 20):
        problems.append(f"{where}: {policy.status} needs a statusReason")
    if policy.status == "not_published" and policy.parts:
        problems.append(f"{where}: not_published must have no parts")
    if policy.status != "not_published" and not policy.parts:
        problems.append(f"{where}: {policy.status} needs at least one part")
    start = int(policy.policyBatch[:4])
    if policy.catYear != start - 1:
        problems.append(f"{where}: catYear {policy.catYear} does not match policyBatch {policy.policyBatch}")
    if program_slugs is not None and policy.slug.startswith("iim-") and policy.slug not in program_slugs:
        problems.append(f"{where}: no matching data/mba/programs/{policy.slug}.json")

    ids = [c.id for p in policy.parts for c in p.components]
    if len(ids) != len(set(ids)):
        problems.append(f"{where}: duplicate component ids")
    part_ids = [p.id for p in policy.parts]
    if len(part_ids) != len(set(part_ids)):
        problems.append(f"{where}: duplicate part ids")

    for part in policy.parts:
        maxima = [c.maxPoints for c in part.components]
        if part.maxRaw is not None and all(m is not None for m in maxima):
            expected = max(maxima) if part.combine == "oneOf" else sum(maxima)  # type: ignore[arg-type]
            if abs(expected - part.maxRaw) > EPS:
                problems.append(f"{where}/{part.id}: maxRaw {part.maxRaw} but components add up to {expected}")
        for c in part.components:
            loc = f"{where}/{c.id}"
            rule: Any = c.rule
            if isinstance(rule, SameAsRule):
                target = next((x for p in policy.parts for x in p.components if x.id == rule.component), None)
                if target is None or target.id == c.id:
                    problems.append(f"{loc}: sameAs points at unknown component {rule.component}")
                    continue
                if isinstance(target.rule, (SameAsRule, UnknownRule)):
                    problems.append(f"{loc}: sameAs must point at a concrete rule")
                    continue
                rule = target.rule
            if isinstance(rule, UnknownRule):
                if c.computable:
                    problems.append(f"{loc}: an unknown rule cannot be computable")
                continue
            if c.computable and c.maxPoints is None:
                problems.append(f"{loc}: computable components need maxPoints")
                continue
            if c.input == "gender" and isinstance(rule, CategoricalRule) and set(rule.map) != set(GENDERS):
                problems.append(f"{loc}: gender map must cover exactly {GENDERS}")
            if c.input == "discipline" and isinstance(rule, CategoricalRule) and set(rule.map) != set(DISCIPLINES):
                problems.append(f"{loc}: discipline map must cover exactly {DISCIPLINES}")
            rules = list(rule.groups.values()) if isinstance(rule, ByGroupRule) else [rule]
            for r in rules:
                values = list(r.map.values()) if isinstance(r, CategoricalRule) else []
                if isinstance(r, (LinearRule, BandsRule)):
                    probe = CompositePolicy.model_construct(parts=[])
                    for x in _probe_values(r):
                        fake = Component.model_construct(rule=r)
                        pts = rule_points(probe, fake, x)
                        if pts is not None:
                            values.append(pts)
                for v in values:
                    if c.maxPoints is not None and (v < -EPS or v > c.maxPoints + EPS):
                        problems.append(f"{loc}: rule gives {v:.4f}, outside 0..{c.maxPoints}")
                        break

    if policy.workedExample is not None:
        problems.append(f"{where}: workedExample present - add a test that reproduces it")
    return problems


# ---------------------------------------------------------------- loading
def load_policies(directory: Path = COMPOSITE_DIR) -> dict[str, CompositePolicy]:
    """Every composite file, parsed. Raises ValueError naming the file on the first schema error."""
    out: dict[str, CompositePolicy] = {}
    for path in sorted(directory.glob("*.json")):
        try:
            policy = CompositePolicy.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001 - re-raised with the file name
            raise ValueError(f"{path.name}: {exc}") from exc
        if policy.slug != path.stem:
            raise ValueError(f"{path.name}: slug {policy.slug!r} does not match the file name")
        out[policy.slug] = policy
    return out


def validate_all(directory: Path = COMPOSITE_DIR, programs_dir: Path = PROGRAMS_DIR) -> list[str]:
    """All problems across the folder; also requires one policy per IIM programmes file."""
    try:
        policies = load_policies(directory)
    except ValueError as exc:
        return [str(exc)]
    program_slugs = {p.stem for p in programs_dir.glob("*.json")}
    problems = [msg for policy in policies.values() for msg in validate_policy(policy, program_slugs=program_slugs)]
    for slug in sorted(program_slugs - set(policies)):
        problems.append(f"{slug}: no composite policy file (add one, with status not_published if need be)")
    return problems
