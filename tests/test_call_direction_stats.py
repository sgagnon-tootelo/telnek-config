import pandas as pd

from call_direction_stats import daily_counts_by_direction, split_direction_stats
from i18n import TRANSLATIONS
from ui.calls_table import (
    build_calls_display_dataframe,
    direction_label,
    filter_calls_by_direction,
    prepare_calls_table_dataframe,
)


def _t(key: str, **kwargs) -> str:
    return TRANSLATIONS["fr"].get(key, key)


def test_split_direction_stats_totals_and_weighted_average():
    rows = [
        {"direction": "inbound", "total_appels": 10, "appels_completes": 6,
         "boites_vocales": 1, "sans_reponse": 0, "duree_moyenne_sec": 100},
        {"direction": "outbound", "total_appels": 30, "appels_completes": 12,
         "boites_vocales": 15, "sans_reponse": 3, "duree_moyenne_sec": 20},
    ]
    s = split_direction_stats(rows)
    assert s["inbound"]["total"] == 10 and s["outbound"]["total"] == 30
    assert s["total"]["total"] == 40
    assert s["total"]["completed"] == 18
    assert s["total"]["voicemail"] == 16
    assert s["total"]["avg_duration"] == 40.0


def test_split_direction_stats_without_outbound_rows():
    s = split_direction_stats([{"direction": "inbound", "total_appels": 5, "duree_moyenne_sec": None}])
    assert s["outbound"]["total"] == 0
    assert s["total"]["total"] == 5
    assert s["total"]["avg_duration"] == 0.0


def test_direction_label_defaults_to_inbound():
    assert direction_label("outbound", _t) == "Sortant"
    assert direction_label("inbound", _t) == "Entrant"
    assert direction_label(None, _t) == "Entrant"
    assert direction_label(float("nan"), _t) == "Entrant"


def test_filter_calls_by_direction():
    df = pd.DataFrame({"id": [1, 2, 3], "direction": ["inbound", "outbound", None]})
    assert list(filter_calls_by_direction(df, "outbound")["id"]) == [2]
    assert list(filter_calls_by_direction(df, "inbound")["id"]) == [1, 3]
    assert len(filter_calls_by_direction(df, "all")) == 3
    no_col = pd.DataFrame({"id": [1]})
    assert len(filter_calls_by_direction(no_col, "outbound")) == 1


def test_history_display_shows_direction_column_only_when_asked():
    df = pd.DataFrame(
        {
            "call_date": ["2026-12-10", "2026-12-10"],
            "call_time": ["10:00", "11:00"],
            "caller_number": ["5145550101", "5145550199"],
            "status": ["completed", "voicemail"],
            "direction": ["inbound", "outbound"],
        }
    )
    prepared = prepare_calls_table_dataframe(df, t_fn=_t)
    with_dir = build_calls_display_dataframe(
        prepared, t_fn=_t, is_admin=False, latency_column_keys=[], include_direction=True
    )
    without = build_calls_display_dataframe(
        prepared, t_fn=_t, is_admin=False, latency_column_keys=[]
    )
    assert list(with_dir["Direction"]) == ["Entrant", "Sortant"]
    assert "Direction" not in without.columns


def test_daily_counts_by_direction():
    df = pd.DataFrame(
        {"call_date": ["2026-12-09", "2026-12-09", "2026-12-10"],
         "direction": ["inbound", "outbound", "inbound"]}
    )
    out = daily_counts_by_direction(df)
    assert out["count"].sum() == 3
    assert set(out["direction"]) == {"inbound", "outbound"}


def test_direction_i18n_keys_exist_in_both_languages():
    for key in ("col_direction", "direction_inbound", "direction_outbound", "direction_total",
                "stats_by_direction", "chart_daily_by_direction"):
        assert key in TRANSLATIONS["fr"] and key in TRANSLATIONS["en"]
