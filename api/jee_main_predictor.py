"""JEE Main rank and JoSAA college predictors.

Rank (marks -> percentile -> rank): the same published marks-vs-percentile rows
and candidate count as the website's own estimate (Website repo
src/content/jeeMarksVsPercentile.ts and src/lib/jeeMarksPercentile.ts), so the
API and the page's fallback give the same answer:
- 2026 rows: Careers360 "JEE Main Marks vs Percentile vs Rank" (2026 table).
- 2025 rows: Vedantu / Careers360 2025 table (100 marks and above only).
- For one mark, each year's rows that include it bound the percentile; the
  range is the union across years.
- rank ~= (100 - percentile) / 100 x 13,04,653 (JEE Main 2026 Session 1,
  Paper 1 candidates who appeared).

Colleges: JoSAA opening/closing ranks for NITs (with IIEST), IIITs and GFTIs,
scraped from josaa.admissions.nic.in (data/reference/jee-main/josaa_orcr.csv).
IITs are left out: they admit on JEE Advanced rank.
"""

from __future__ import annotations

import math
import re
from typing import Any

import pandas as pd

CANDIDATES_2026 = 1_304_653

# (max_marks, min_marks, high_percentile, low_percentile), as published.
PERCENTILE_ROWS: dict[int, list[tuple[int, int, float, float]]] = {
    2026: [
        (300, 291, 100, 99.999),
        (292, 280, 99.99890732, 99.99617561),
        (279, 271, 99.99417236, 99.99153171),
        (268, 259, 99.99034797, 99.97687156),
        (258, 250, 99.97413985, 99.95228621),
        (249, 240, 99.95028296, 99.91549924),
        (239, 230, 99.91395128, 99.87060821),
        (229, 220, 99.86150253, 99.78191884),
        (219, 210, 99.77499852, 99.69159044),
        (209, 200, 99.68494329, 99.57503767),
        (199, 190, 99.56019541, 99.40858575),
        (189, 180, 99.39319714, 99.17311273),
        (179, 170, 99.1567225, 98.87981861),
        (169, 160, 98.85149993, 98.52824811),
        (159, 150, 98.49801724, 98.09290531),
        (149, 140, 98.07460288, 97.54301298),
        (139, 130, 97.4927496, 96.87838902),
        (129, 120, 96.80927687, 96.0687115),
        (119, 110, 95.983027, 95.05625037),
        (109, 100, 94.96737888, 93.8020333),
        (99, 90, 93.67910655, 92.21882783),
        (89, 80, 92.05811248, 90.27631202),
        (79, 70, 90.0448455, 87.51810893),
        (69, 60, 87.33654157, 83.89085926),
        (59, 50, 83.5119717, 78.35114254),
        (49, 40, 77.81927947, 69.5797271),
        (39, 30, 68.80219265, 56.09102043),
        (29, 20, 54.01037138, 36.58463962),
        (19, 10, 35.2885364, 18.16647924),
        (9, 0, 17.14582299, 5.71472799),
    ],
    2025: [
        (300, 300, 100, 100),
        (280, 271, 99.997394, 99.994681),
        (270, 260, 99.994681, 99.98878),
        (259, 241, 99.988551, 99.956404),
        (240, 222, 99.956364, 99.901123),
        (222, 201, 99.901123, 99.795063),
        (200, 180, 99.782472, 99.573193),
        (180, 161, 99.573193, 99.239937),
        (160, 141, 99.239937, 98.732389),
        (140, 119, 98.7322, 96.978108),
        (119, 100, 96.978108, 96.06485),
    ],
}


def rank_from_percentile(percentile: float, candidates: int = CANDIDATES_2026) -> int:
    """rank ~= (100 - percentile) x candidates / 100, never below 1 (half up, like the website)."""
    return max(1, math.floor((100 - percentile) * candidates / 100 + 0.5))


def _year_range(rows: list[tuple[int, int, float, float]], marks: int) -> tuple[float, float] | None:
    hits = [r for r in rows if r[1] <= marks <= r[0]]
    if not hits:
        return None
    low = max(r[3] for r in hits)
    high = min(r[2] for r in hits)
    if low <= high:
        return low, high
    # Rows that disagree at a shared edge: keep everything they say.
    return min(r[3] for r in hits), max(r[2] for r in hits)


def percentile_for_marks(marks: int) -> tuple[float, float] | None:
    """(low, high) percentile for a whole mark 0-300: the union of every year's range."""
    ranges = [r for r in (_year_range(rows, marks) for rows in PERCENTILE_ROWS.values()) if r]
    if not ranges:
        return None
    return min(r[0] for r in ranges), max(r[1] for r in ranges)


class JEEMainRankPredictor:
    """Marks -> percentile range -> rank range, from the published 2025/2026 rows."""

    # Where the estimate sits between the best and the worst rank of the range.
    # A harder shift means the same marks are worth a better rank.
    SHIFT_POSITION = {
        "very_difficult": 0.2,
        "difficult": 0.35,
        "moderate": 0.5,
        "easy": 0.65,
    }

    def predict(self, marks: float, shift_level: str = "moderate") -> dict[str, Any]:
        self._validate_inputs(marks, shift_level)
        whole = min(300, max(0, math.floor(marks + 0.5)))
        band = percentile_for_marks(whole)
        if band is None:  # every whole mark 0-300 is covered; kept as a guard
            raise ValueError("No percentile data for these marks")
        low, high = band
        best = rank_from_percentile(high)
        worst = rank_from_percentile(low)
        estimated = max(1, math.floor(best + (worst - best) * self.SHIFT_POSITION[shift_level] + 0.5))
        return {
            "marks": marks,
            "shift_level": shift_level,
            "percentile_range": (math.floor(low * 10000) / 10000, math.ceil(high * 10000) / 10000),
            "estimated_rank": estimated,
            "rank_range": (best, worst),
            "confidence": "High" if marks >= 120 else "Medium",
        }

    def _validate_inputs(self, marks: Any, shift_level: str) -> None:
        if not isinstance(marks, (int, float)):
            raise ValueError("Marks must be a number")
        if marks < 0 or marks > 300:
            raise ValueError("Marks must be between 0 and 300")
        if shift_level not in self.SHIFT_POSITION:
            raise ValueError("Invalid shift level")


# Request values the website and older clients send -> JoSAA seat types.
CATEGORY_ALIASES = {
    "GEN": "OPEN",
    "GENERAL": "OPEN",
    "OPEN": "OPEN",
    "UR": "OPEN",
    "GEN-EWS": "EWS",
    "GENEWS": "EWS",
    "EWS": "EWS",
    "OBC": "OBC-NCL",
    "OBC-NCL": "OBC-NCL",
    "OBCNCL": "OBC-NCL",
    "SC": "SC",
    "ST": "ST",
}
QUOTA_ALIASES = {
    "AI": "AI",
    "ALL INDIA": "AI",
    "ALL-INDIA": "AI",
    "OS": "OS",
    "OTHER STATE": "OS",
    "OUT OF STATE": "OS",
    "HS": "HS",
    "HOME STATE": "HS",
    "GO": "GO",
    "JK": "JK",
    "LA": "LA",
}
POOL_ALIASES = {
    "GENDER-NEUTRAL": "Gender-Neutral",
    "GENDER NEUTRAL": "Gender-Neutral",
    "NEUTRAL": "Gender-Neutral",
    "FEMALE-ONLY": "Female-only",
    "FEMALE ONLY": "Female-only",
    "FEMALE": "Female-only",
}
# Domicile quotas JoSAA uses instead of HS for one state at one NIT:
# state -> (quota, institute_short).
SPECIAL_HOME_QUOTAS = {
    "Goa": ("GO", "NIT Goa"),
    "Jammu and Kashmir": ("JK", "NIT Srinagar"),
    "Ladakh": ("LA", "NIT Srinagar"),
}

# States and union territories accepted as home_state (JoSAA state of eligibility).
STATES = [
    "Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chandigarh",
    "Chhattisgarh", "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand", "Karnataka", "Kerala", "Ladakh", "Lakshadweep",
    "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Puducherry",
    "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand",
    "West Bengal",
]


def normalise_category(value: str) -> tuple[str, bool]:
    """'OBC-NCL (PwD)', 'GEN-EWS-PWD', 'General' ... -> (seat type, pwd)."""
    text = value.strip().upper()
    pwd = "PWD" in text
    text = re.sub(r"[\s(]*PWD\)?", "", text).strip(" -_()")
    if text not in CATEGORY_ALIASES:
        raise ValueError(f"Unknown category: {value}")
    return CATEGORY_ALIASES[text], pwd


def normalise_quota(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    text = value.strip().upper()
    if text not in QUOTA_ALIASES:
        raise ValueError(f"Unknown quota: {value}")
    return QUOTA_ALIASES[text]


def normalise_pool(value: str | None) -> str:
    if value is None or not value.strip():
        return "Gender-Neutral"
    text = value.strip().upper()
    if text not in POOL_ALIASES:
        raise ValueError(f"Unknown pool: {value}")
    return POOL_ALIASES[text]


class JoSAACollegePredictor:
    """NIT / IIIT / GFTI programmes a JEE Main rank reaches, with a chance label."""

    TOTAL_CANDIDATES = CANDIDATES_2026
    RANK_BUFFER = 1000
    MEDIUM_GAP = 2000
    PRIORITY = {"High": 1, "Medium": 2, "Low": 3}
    INSTITUTE_TYPES = ("NIT", "IIIT", "GFTI")
    REQUIRED_COLS = {
        "year", "round", "institute", "institute_short", "institute_type", "state", "home_states",
        "program_name", "quota", "seat_type", "gender", "opening_rank", "closing_rank",
    }

    def __init__(self, csv_path: str):
        self.df = self._load(csv_path)
        latest_year = int(self.df["year"].max())
        self.latest_year = latest_year
        self.latest_round = int(self.df.loc[self.df["year"] == latest_year, "round"].max())
        self.states = list(STATES)

    def _load(self, csv_path: str) -> pd.DataFrame:
        df = pd.read_csv(csv_path, dtype=str, keep_default_na=False)
        missing = self.REQUIRED_COLS - set(df.columns)
        if missing:
            raise ValueError(f"CSV missing required columns: {sorted(missing)}")
        for col in df.columns:
            df[col] = df[col].str.strip()
        for col in ("year", "round", "opening_rank", "closing_rank"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["year", "round", "closing_rank"])
        for col in ("year", "round", "closing_rank"):
            df[col] = df[col].astype(int)
        df = df[df["institute_type"].isin(self.INSTITUTE_TYPES)]
        df["home_state_set"] = df["home_states"].map(lambda s: frozenset(x.strip() for x in s.split(";") if x.strip()))
        return df.reset_index(drop=True)

    def available_rounds(self) -> dict[int, list[int]]:
        pairs = self.df[["year", "round"]].drop_duplicates()
        return {int(y): sorted(int(r) for r in g["round"]) for y, g in pairs.groupby("year")}

    def match_state(self, value: str | None) -> str | None:
        """Case-insensitive match against STATES ('&' and 'and' are equal), plus old names."""
        if value is None or not value.strip():
            return None

        def key(s: str) -> str:
            return re.sub(r"[^a-z]", "", s.lower().replace("&", "and"))

        aliases = {"jandk": "Jammu and Kashmir", "nctofdelhi": "Delhi", "newdelhi": "Delhi",
                   "orissa": "Odisha", "pondicherry": "Puducherry", "uttaranchal": "Uttarakhand",
                   "andamanandnicobar": "Andaman and Nicobar Islands", "damananddiu": "Dadra and Nagar Haveli and Daman and Diu",
                   "dadraandnagarhaveli": "Dadra and Nagar Haveli and Daman and Diu"}
        wanted = key(value)
        for state in self.states:
            if key(state) == wanted:
                return state
        if wanted in aliases:
            return aliases[wanted]
        raise ValueError(f"Unknown home_state: {value}")

    def percentile_to_rank(self, percentile: float) -> int:
        return rank_from_percentile(percentile, self.TOTAL_CANDIDATES)

    def _chance(self, gap: int) -> str:
        if gap >= 0:
            return "High"
        if gap >= -self.MEDIUM_GAP:
            return "Medium"
        return "Low"

    def _quota_mask(self, df: pd.DataFrame, quota: str | None, home_state: str | None) -> pd.Series:
        """Rows a candidate can claim. AI is open to everyone.

        With a home state: HS at institutes whose HS quota covers that state
        (GO at NIT Goa for Goa, JK/LA at NIT Srinagar), OS everywhere else.
        Without one: the quota asked for (HS, OS, GO, JK, LA), OS by default;
        AI means 'no state seats', so OS where an institute splits.
        """
        if home_state:
            is_ai = df["quota"] == "AI"
            hs_home = df["home_state_set"].map(lambda states: home_state in states)
            home_institute = hs_home.copy()
            special_rows = pd.Series(False, index=df.index)
            if home_state in SPECIAL_HOME_QUOTAS:
                code, short = SPECIAL_HOME_QUOTAS[home_state]
                at_inst = df["institute_short"] == short
                special_rows = at_inst & (df["quota"] == code)
                home_institute = home_institute | at_inst
            return is_ai | (hs_home & (df["quota"] == "HS")) | special_rows | (~home_institute & (df["quota"] == "OS"))
        wanted = quota if quota and quota != "AI" else "OS"
        return df["quota"].isin(["AI", wanted])

    def predict(
        self,
        user_rank: int,
        category: str,
        quota: str | None = None,
        pool: str | None = None,
        top_n: int = 30,
        home_state: str | None = None,
        category_rank: int | None = None,
        institute_types: list[str] | None = None,
        year: int | None = None,
        round_no: int | None = None,
    ) -> list[dict[str, Any]]:
        seat_type, pwd = normalise_category(category)
        quota_code = normalise_quota(quota)
        pool_name = normalise_pool(pool)
        state = self.match_state(home_state)
        year = year or self.latest_year
        if round_no is None:
            years = self.df[self.df["year"] == year]
            round_no = int(years["round"].max()) if not years.empty else self.latest_round

        df = self.df[(self.df["year"] == year) & (self.df["round"] == round_no)]
        if institute_types:
            df = df[df["institute_type"].isin([t.upper() for t in institute_types])]

        # OPEN seats are open to every category; a category candidate also has
        # their own seats. PwD candidates add the PwD seats of both.
        seats = ["OPEN"] if seat_type == "OPEN" else ["OPEN", seat_type]
        if pwd:
            seats += [f"{s} (PwD)" for s in seats]
        df = df[df["seat_type"].isin(seats)]

        df = df[self._quota_mask(df, quota_code, state)]

        if pool_name == "Gender-Neutral":
            df = df[df["gender"] == "Gender-Neutral"]
        # Female candidates compete for both the gender-neutral and the female-only seats.
        if df.empty:
            return []

        # OPEN ranks are CRL; category seats close on category ranks.
        own_rank = category_rank if category_rank else user_rank
        compare = df["seat_type"].map(lambda s: user_rank if s.startswith("OPEN") else own_rank)
        df = df.assign(rank_gap=df["closing_rank"] - compare, rank_used=compare)
        df = df[df["rank_gap"] >= -self.RANK_BUFFER]
        if df.empty:
            return []

        df = df.assign(chance=df["rank_gap"].apply(self._chance))
        df = df.assign(priority=df["chance"].map(self.PRIORITY))
        # One institute = its best-chance rows only, so the closing rank and the
        # programmes shown are the ones that earned the label.
        best = df.groupby("institute")["priority"].transform("min")
        df = df[df["priority"] == best]
        # Among those, the closing rank shown is the hardest one (smallest gap)
        # of its seat rows; programmes are every programme with that label.
        df = df.sort_values(["rank_gap", "closing_rank"])
        results = []
        for institute, rows in df.groupby("institute", sort=False):
            top = rows.iloc[0]
            results.append(
                {
                    "institute": str(institute),
                    "institute_short": str(top["institute_short"]),
                    "institute_type": str(top["institute_type"]),
                    "state": str(top["state"]),
                    "program_name": sorted(set(rows["program_name"])),
                    "closing_rank": int(top["closing_rank"]),
                    "seat_type": str(top["seat_type"]),
                    "quota": str(top["quota"]),
                    "gender": str(top["gender"]),
                    "chance": str(top["chance"]),
                    "_priority": int(top["priority"]),
                    "_rank_gap": int(top["rank_gap"]),
                }
            )
        results.sort(key=lambda r: (r["_priority"], r["_rank_gap"], r["closing_rank"]))
        for r in results:
            del r["_priority"], r["_rank_gap"]
        return results[:top_n]
