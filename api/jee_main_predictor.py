"""JEE Main rank and NIT college predictors.

Ported unchanged in behaviour from the chatbot backend (proChatbot,
app/services/rank_predictor.py and app/services/college_predictor.py), which
served /jee-main/predict-rank and /jee-main/predict-colleges to the website.
Same inputs give the same outputs, so the website can use either service.

Data: data/reference/jee-main/josaa_nit_closing_ranks.csv holds the NIT rows of
the chatbot's data.csv (JoSAA opening/closing ranks for 2016 R6, 2019 R7,
2020 R6 and 2021 R1). Like the original, every year in the file is used.
"""

from __future__ import annotations

from typing import Any

import pandas as pd


class JEEMainRankPredictor:
    """Rule-based marks -> percentile -> AIR mapping (averaged bands)."""

    MARKS_BANDS = [
        {"marks_min": 280, "marks_max": 300, "p_min": 99.99, "p_max": 100.00, "r_min": 1, "r_max": 50},
        {"marks_min": 260, "marks_max": 279, "p_min": 99.95, "p_max": 99.98, "r_min": 51, "r_max": 500},
        {"marks_min": 240, "marks_max": 259, "p_min": 99.90, "p_max": 99.94, "r_min": 501, "r_max": 1500},
        {"marks_min": 220, "marks_max": 239, "p_min": 99.70, "p_max": 99.89, "r_min": 1501, "r_max": 3000},
        {"marks_min": 200, "marks_max": 219, "p_min": 99.40, "p_max": 99.69, "r_min": 3001, "r_max": 6000},
        {"marks_min": 180, "marks_max": 199, "p_min": 99.00, "p_max": 99.39, "r_min": 6001, "r_max": 12000},
        {"marks_min": 160, "marks_max": 179, "p_min": 98.30, "p_max": 98.99, "r_min": 12001, "r_max": 21000},
        {"marks_min": 140, "marks_max": 159, "p_min": 97.00, "p_max": 98.29, "r_min": 21001, "r_max": 35000},
        {"marks_min": 120, "marks_max": 139, "p_min": 95.00, "p_max": 96.99, "r_min": 35001, "r_max": 60000},
        {"marks_min": 100, "marks_max": 119, "p_min": 90.00, "p_max": 94.99, "r_min": 60001, "r_max": 100000},
        {"marks_min": 80, "marks_max": 99, "p_min": 85.00, "p_max": 89.99, "r_min": 100001, "r_max": 150000},
        {"marks_min": 60, "marks_max": 79, "p_min": 75.00, "p_max": 84.99, "r_min": 150001, "r_max": 250000},
        {"marks_min": 0, "marks_max": 59, "p_min": 0.00, "p_max": 74.99, "r_min": 250001, "r_max": 1000000},
    ]

    SHIFT_RANK_ADJUSTMENT = {
        "very_difficult": -600,
        "difficult": -350,
        "moderate": 0,
        "easy": 450,
    }

    def predict(self, marks: float, shift_level: str = "moderate") -> dict[str, Any]:
        self._validate_inputs(marks, shift_level)

        band = self._find_band(marks)
        estimated_rank = self._interpolate_rank(band, marks)
        estimated_rank = max(1, estimated_rank + self.SHIFT_RANK_ADJUSTMENT[shift_level])

        rank_low, rank_high = self._rank_buffer(estimated_rank)
        percentile_low, percentile_high = self._estimate_percentile(band, marks)

        return {
            "marks": marks,
            "shift_level": shift_level,
            "percentile_range": (percentile_low, percentile_high),
            "estimated_rank": estimated_rank,
            "rank_range": (rank_low, rank_high),
            "confidence": "High" if marks >= 120 else "Medium",
        }

    def _validate_inputs(self, marks: Any, shift_level: str) -> None:
        if not isinstance(marks, (int, float)):
            raise ValueError("Marks must be a number")
        if marks < 0 or marks > 300:
            raise ValueError("Marks must be between 0 and 300")
        if shift_level not in self.SHIFT_RANK_ADJUSTMENT:
            raise ValueError("Invalid shift level")

    def _find_band(self, marks: float) -> dict[str, float]:
        for band in self.MARKS_BANDS:
            if band["marks_min"] <= marks <= band["marks_max"]:
                return band
        # Fractional marks between two bands (e.g. 259.5) fall to the lowest band, as before.
        return self.MARKS_BANDS[-1]

    @staticmethod
    def _interpolate_rank(band: dict[str, float], marks: float) -> int:
        marks_range = band["marks_max"] - band["marks_min"]
        rank_range = band["r_max"] - band["r_min"]
        if marks_range == 0:
            return int(band["r_min"])
        position = (marks - band["marks_min"]) / marks_range
        return int(band["r_max"] - (position * rank_range))

    @staticmethod
    def _rank_buffer(rank: int) -> tuple[int, int]:
        if rank <= 5000:
            buffer = 200
        elif rank <= 20000:
            buffer = 300
        elif rank <= 50000:
            buffer = 400
        else:
            buffer = 500
        return max(1, rank - buffer), rank + buffer

    @staticmethod
    def _estimate_percentile(band: dict[str, float], marks: float) -> tuple[float, float]:
        marks_range = max(1, band["marks_max"] - band["marks_min"])
        position = (marks - band["marks_min"]) / marks_range
        est_p = band["p_min"] + (position * (band["p_max"] - band["p_min"]))
        return round(est_p - 0.15, 2), round(est_p + 0.15, 2)


class NITCollegePredictor:
    """NIT programmes whose closing rank a JEE Main rank reaches, with a chance label."""

    TOTAL_CANDIDATES = 1_400_000
    RANK_BUFFER = 1000
    MEDIUM_GAP = 2000
    PRIORITY = {"High": 1, "Medium": 2, "Low": 3}
    REQUIRED_COLS = {"institute_type", "quota", "pool", "category", "institute_short", "program_name", "closing_rank"}

    def __init__(self, csv_path: str):
        self.df = self._load(csv_path)

    def _load(self, csv_path: str) -> pd.DataFrame:
        df = pd.read_csv(csv_path)
        missing = self.REQUIRED_COLS - set(df.columns)
        if missing:
            raise ValueError(f"CSV missing required columns: {sorted(missing)}")
        for col in ["institute_type", "quota", "pool", "category"]:
            df[col] = df[col].astype(str).str.strip().str.upper()
        df["closing_rank"] = pd.to_numeric(df["closing_rank"], errors="coerce")
        df = df.dropna(subset=["closing_rank"])
        df["closing_rank"] = df["closing_rank"].astype(int)
        return df

    def percentile_to_rank(self, percentile: float) -> int:
        return max(1, int((100 - percentile) * self.TOTAL_CANDIDATES / 100))

    def _chance(self, gap: int) -> str:
        if gap >= 0:
            return "High"
        if gap >= -self.MEDIUM_GAP:
            return "Medium"
        return "Low"

    def predict(self, user_rank: int, category: str, quota: str, pool: str, top_n: int = 10) -> list[dict[str, Any]]:
        df = self.df
        category = category.strip().upper()
        quota = quota.strip().upper()
        pool = pool.strip().upper()

        df = df[df["institute_type"].str.contains("NIT", case=False, na=False)]
        if df.empty:
            return []

        df = df.assign(rank_gap=df["closing_rank"] - user_rank)
        df = df[df["rank_gap"] >= -self.RANK_BUFFER]
        if df.empty:
            return []

        if category == "GEN":
            df = df[df["category"] == "GEN"]
        else:
            df = df[df["category"].isin(["GEN", category])]
        if df.empty:
            return []

        # Quota and seat pool narrow the list only when they match something.
        df_quota = df[df["quota"] == quota]
        if not df_quota.empty:
            df = df_quota

        if pool == "GENDER-NEUTRAL":
            df_pool = df[df["pool"] == "GENDER-NEUTRAL"]
        else:
            df_pool = df[df["pool"].isin(["GENDER-NEUTRAL", "FEMALE-ONLY"])]
        if not df_pool.empty:
            df = df_pool

        df = df.assign(chance=df["rank_gap"].apply(self._chance))
        df = df.assign(priority=df["chance"].map(self.PRIORITY))
        # One institute = its best-chance rows only, so the closing rank and the
        # programmes shown are the ones that earned the label (the chatbot version
        # mixed the min rank of every row with the best label of any row).
        best = df.groupby("institute_short")["priority"].transform("min")
        df = df[df["priority"] == best]

        grouped = (
            df.groupby("institute_short")
            .agg(
                {
                    "program_name": lambda x: sorted(set(x)),
                    "closing_rank": "min",
                    "priority": "min",
                    "chance": lambda x: sorted(set(x), key=lambda c: self.PRIORITY[c])[0],
                }
            )
            .reset_index()
            .sort_values(by=["priority", "closing_rank"])
            .head(top_n)
        )

        return [
            {
                "institute_short": str(row["institute_short"]),
                "program_name": list(row["program_name"]),
                "closing_rank": int(row["closing_rank"]),
                "chance": str(row["chance"]),
            }
            for row in grouped.to_dict(orient="records")
        ]
