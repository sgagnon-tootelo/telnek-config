"""Statistiques entrant / sortant / total (AME-10). Fonctions pures, testables."""

from __future__ import annotations

from typing import Any

import pandas as pd

DIRECTIONS = ("inbound", "outbound", "total")


def _num(value: Any) -> float:
    try:
        if value is None or pd.isna(value):
            return 0.0
    except (TypeError, ValueError):
        return 0.0
    return float(value)


def split_direction_stats(rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Lignes de vw_stats_appels_direction -> {inbound, outbound, total}.

    Durée moyenne totale pondérée par le nombre d'appels ayant une durée.
    """
    out: dict[str, dict[str, float]] = {}
    for d in ("inbound", "outbound"):
        row = next((r for r in rows if str(r.get("direction")) == d), {}) or {}
        out[d] = {
            "total": _num(row.get("total_appels")),
            "completed": _num(row.get("appels_completes")),
            "voicemail": _num(row.get("boites_vocales")),
            "no_answer": _num(row.get("sans_reponse")),
            "avg_duration": _num(row.get("duree_moyenne_sec")),
        }
    total = {
        k: out["inbound"][k] + out["outbound"][k]
        for k in ("total", "completed", "voicemail", "no_answer")
    }
    weighted = sum(out[d]["avg_duration"] * out[d]["total"] for d in ("inbound", "outbound"))
    total["avg_duration"] = round(weighted / total["total"], 1) if total["total"] else 0.0
    out["total"] = total
    return out


def daily_counts_by_direction(df: pd.DataFrame) -> pd.DataFrame:
    """Appels par jour et par direction (colonnes call_date, direction)."""
    if df.empty or "call_date" not in df.columns:
        return pd.DataFrame(columns=["call_date", "direction", "count"])
    work = df[["call_date"] + (["direction"] if "direction" in df.columns else [])].copy()
    if "direction" not in work.columns:
        work["direction"] = "inbound"
    work["direction"] = work["direction"].fillna("inbound")
    return (
        work.groupby(["call_date", "direction"]).size().reset_index(name="count")
        .sort_values("call_date")
    )
