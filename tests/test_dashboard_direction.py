"""Dashboard: filtre Tous / Entrants / Sortants pour Dernier appel et Statistiques (AME-10)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

import views.dashboard as dashboard
from dashboard_data import (
    DIRECTION_FILTERS,
    attach_company_names,
    direction_label,
    direction_query_filter,
    filter_calls_by_direction,
    last_call_heading_keys,
    matches_direction,
    normalize_direction,
    select_last_call,
    status_label,
    summarize_calls,
)
from i18n import TRANSLATIONS, t

ROWS = [
    {"id": "a", "client_id": "c1", "direction": "inbound", "started_at": "2026-12-12T18:00:00+00:00",
     "status": "completed", "duration_seconds": 60, "caller_number": "+15145550001"},
    {"id": "b", "client_id": "c1", "direction": None, "started_at": "2026-12-12T18:10:00+00:00",
     "status": "abandoned", "duration_seconds": 10, "caller_number": "+15145550002"},
    {"id": "c", "client_id": "c2", "direction": "outbound", "started_at": "2026-12-12T19:40:00+00:00",
     "status": "completed", "duration_seconds": 52, "caller_number": "+15149474976",
     "message_taken": True},
    {"id": "d", "client_id": "c3", "direction": "outbound", "started_at": "2026-12-12T19:00:00+00:00",
     "status": "missed", "duration_seconds": None, "caller_number": "+15145550003"},
    {"id": "e", "client_id": "c2", "direction": "inbound", "started_at": None,
     "status": "in_progress", "caller_number": "+15145550004"},
]
NAMES = {"c1": "Telnek Développement", "c2": "Pizzeria"}


def _t(lang: str):
    return lambda key, **kw: t(key, {"ui_lang": lang}, **kw)


def _ids(rows):
    return [r["id"] for r in rows]


# --- direction normalization / filtering -----------------------------------

def test_direction_filters_constant():
    assert DIRECTION_FILTERS == ("all", "inbound", "outbound")


@pytest.mark.parametrize(
    "value, expected",
    [
        ("outbound", "outbound"),
        ("Outbound", "outbound"),
        ("inbound", "inbound"),
        (None, "inbound"),
        ("", "inbound"),
        (float("nan"), "inbound"),
        ("weird", "inbound"),
    ],
)
def test_normalize_direction_treats_null_as_inbound(value, expected):
    assert normalize_direction(value) == expected


def test_filter_all_keeps_everything():
    assert _ids(filter_calls_by_direction(ROWS, "all")) == ["a", "b", "c", "d", "e"]
    assert _ids(filter_calls_by_direction(ROWS, None)) == ["a", "b", "c", "d", "e"]


def test_filter_inbound_includes_legacy_null_direction():
    assert _ids(filter_calls_by_direction(ROWS, "inbound")) == ["a", "b", "e"]


def test_filter_outbound_only_outbound():
    assert _ids(filter_calls_by_direction(ROWS, "outbound")) == ["c", "d"]


def test_filter_empty_rows():
    assert filter_calls_by_direction(None, "all") == []
    assert filter_calls_by_direction([], "outbound") == []


def test_matches_direction():
    assert matches_direction(None, "inbound")
    assert not matches_direction(None, "outbound")
    assert matches_direction("outbound", "all")


def test_direction_query_filter_for_appels():
    assert direction_query_filter("all") is None
    assert direction_query_filter("inbound") == (
        "or_",
        "direction.eq.inbound,direction.is.null",
    )
    assert direction_query_filter("outbound") == ("eq", "outbound")


# --- last call --------------------------------------------------------------

def test_select_last_call_all_picks_latest_outbound():
    last = select_last_call(ROWS, "all")
    assert last["id"] == "c"
    assert last["direction"] == "outbound"


def test_select_last_call_inbound_ignores_newer_outbound():
    assert select_last_call(ROWS, "inbound")["id"] == "b"  # legacy NULL = inbound


def test_select_last_call_outbound():
    assert select_last_call(ROWS, "outbound")["id"] == "c"


def test_select_last_call_none_when_no_match():
    inbound_only = [r for r in ROWS if r["direction"] != "outbound"]
    assert select_last_call(inbound_only, "outbound") is None
    assert select_last_call([], "all") is None
    assert select_last_call([{"id": "x", "started_at": None}], "all") is None


def test_select_last_call_handles_z_suffix_and_naive():
    rows = [
        {"id": "1", "started_at": "2026-12-12T19:00:00Z", "direction": "inbound"},
        {"id": "2", "started_at": "2026-12-12T19:30:00", "direction": "outbound"},
    ]
    assert select_last_call(rows, "all")["id"] == "2"


@pytest.mark.parametrize(
    "direction, fr, en",
    [
        (None, "Entrant", "Inbound"),
        ("inbound", "Entrant", "Inbound"),
        ("outbound", "Sortant", "Outbound"),
    ],
)
def test_direction_label_fr_en(direction, fr, en):
    assert direction_label(normalize_direction(direction), _t("fr")) == fr
    assert direction_label(normalize_direction(direction), _t("en")) == en


def test_last_call_headings_do_not_say_received_for_all():
    assert last_call_heading_keys("all") == ("last_call_global_all", "last_call_metric_all")
    fr, en = _t("fr"), _t("en")
    assert fr("last_call_global_all") == "🕒 Dernier appel – Tous les clients"
    assert en("last_call_global_all") == "🕒 Last call – All clients"
    assert "reçu" not in fr("last_call_metric_all")
    assert "received" not in en("last_call_metric_all")
    assert fr(last_call_heading_keys("outbound")[0]) == "🕒 Dernier appel sortant – Tous les clients"
    assert en(last_call_heading_keys("outbound")[1]) == "🕒 Last outbound call"
    assert fr(last_call_heading_keys("inbound")[1]) == "🕒 Dernier appel entrant"
    assert en(last_call_heading_keys("inbound")[0]) == "🕒 Last inbound call – All clients"


def test_direction_filter_labels_exist_fr_en():
    for lang, expected in (("fr", ["Tous", "Entrants", "Sortants"]),
                           ("en", ["All", "Inbound", "Outbound"])):
        assert [_t(lang)(f"direction_filter_{d}") for d in DIRECTION_FILTERS] == expected


# --- status labels ----------------------------------------------------------


@pytest.mark.parametrize(
    "status, fr, en",
    [
        ("completed", "Terminé", "Completed"),
        ("abandoned", "Abandonné", "Abandoned"),
        ("transferred", "Transféré", "Transferred"),
        ("in_progress", "En cours", "In progress"),
        ("voicemail", "Message vocal", "Voicemail"),
        ("missed", "Manqué", "Missed"),
        ("weird_status", "weird_status", "weird_status"),
        (None, "—", "—"),
    ],
)
def test_status_label_localized(status, fr, en):
    assert status_label(status, _t("fr")) == fr
    assert status_label(status, _t("en")) == en


def test_status_labels_match_view_in_french():
    # vw_appels_clients.status_label (French) mapping.
    view = {"completed": "Terminé", "abandoned": "Abandonné",
            "transferred": "Transféré", "voicemail": "Message vocal"}
    for status, label in view.items():
        assert status_label(status, _t("fr")) == label


# --- company names ----------------------------------------------------------


def test_attach_company_names_fallback_client_id():
    out = attach_company_names(ROWS, NAMES)
    by_id = {r["company_name"] for r in out}
    assert by_id == {"Telnek Développement", "Pizzeria", "c3"}
    assert [r["direction"] for r in out] == [
        "inbound", "inbound", "outbound", "outbound", "inbound"
    ]
    assert "company_name" not in ROWS[0]  # input not mutated


def test_attach_company_names_without_names():
    out = attach_company_names([{"client_id": "c9", "direction": None}], None)
    assert out == [{"client_id": "c9", "direction": "inbound", "company_name": "c9"}]


# --- cumulative stats -------------------------------------------------------


def _summary(direction):
    rows = attach_company_names(filter_calls_by_direction(ROWS, direction), NAMES)
    return summarize_calls(pd.DataFrame(rows))


def test_cumulative_stats_all_includes_outbound():
    s = _summary("all")
    assert s["total"] == 5
    assert s["completed"] == 2
    assert s["abandoned"] == 1
    assert s["messages"] == 1


def test_cumulative_stats_inbound_and_outbound():
    inbound = _summary("inbound")
    outbound = _summary("outbound")
    assert inbound["total"] == 3
    assert inbound["messages"] == 0
    assert outbound["total"] == 2
    assert outbound["completed"] == 1
    assert outbound["messages"] == 1
    assert inbound["total"] + outbound["total"] == _summary("all")["total"]


def test_cumulative_stats_per_client_company_names():
    clients = _summary("all")["clients"].set_index("client_id")
    assert clients.loc["c1", "company_name"] == "Telnek Développement"
    assert clients.loc["c1", "total"] == 2
    assert clients.loc["c2", "company_name"] == "Pizzeria"
    assert clients.loc["c2", "total"] == 2
    assert clients.loc["c3", "company_name"] == "c3"  # unknown client -> client_id
    outbound = _summary("outbound")["clients"].set_index("client_id")
    assert set(outbound.index) == {"c2", "c3"}
    assert outbound.loc["c2", "company_name"] == "Pizzeria"


# --- dashboard queries against public.appels (fake Supabase client) ---------


class _Query:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.filters = []
        self.desc = False
        self.limit_n = None
        self.rng = None

    def select(self, columns):
        self.client.calls.append((self.table, "select", columns))
        return self

    def order(self, column, desc=False):
        self.desc = desc
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    def gte(self, column, value):
        self.filters.append(("gte", column, value))
        return self

    def eq(self, column, value):
        self.filters.append(("eq", column, value))
        return self

    def or_(self, expr):
        self.filters.append(("or_", expr))
        return self

    def in_(self, column, values):
        self.filters.append(("in_", column, list(values)))
        return self

    def range(self, start, end):
        self.rng = (start, end)
        return self

    def execute(self):
        self.client.calls.append((self.table, "filters", list(self.filters), self.rng))
        if self.table == "clients":
            ids = next(f[2] for f in self.filters if f[0] == "in_")
            data = [{"id": k, "company_name": v} for k, v in NAMES.items() if k in ids]
            return SimpleNamespace(data=data)
        rows = [dict(r) for r in self.client.rows]
        for f in self.filters:
            if f[0] == "gte":
                rows = [r for r in rows if r.get(f[1]) and r[f[1]] >= f[2]]
            elif f[0] == "eq":
                rows = [r for r in rows if r.get(f[1]) == f[2]]
            elif f[0] == "or_":
                rows = [r for r in rows if r.get("direction") in (None, "inbound")]
        if self.table == "appels":
            rows.sort(key=lambda r: r.get("started_at") or "", reverse=self.desc)
        if self.rng is not None:
            rows = rows[self.rng[0]: self.rng[1] + 1]
        if self.limit_n is not None:
            rows = rows[: self.limit_n]
        return SimpleNamespace(data=rows)


class _FakeSupabase:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def table(self, name):
        return _Query(self, name)


def _ctx(rows):
    sb = _FakeSupabase(rows)
    return SimpleNamespace(supabase=sb), sb


def _tables(sb):
    return {c[0] for c in sb.calls}


class _Recorder:
    """Captures streamlit calls made by the dashboard renderers."""

    def __init__(self):
        self.metrics = []
        self.captions = []
        self.subheaders = []
        self.infos = []
        self.frames = []
        self.session_state = {"ui_lang": "fr"}

    def metric(self, label, value, delta=None):
        self.metrics.append((label, value, delta))

    def caption(self, text):
        self.captions.append(text)

    def subheader(self, text):
        self.subheaders.append(text)

    def info(self, text):
        self.infos.append(text)

    def dataframe(self, frame, **kwargs):
        self.frames.append(frame)


def _render_ctx(rows, lang="fr"):
    ctx, sb = _ctx(rows)
    ctx.t_fn = _t(lang)
    ctx.is_admin = False
    return ctx, sb


@pytest.fixture
def rec(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(dashboard, "st", recorder)
    return recorder


def test_render_last_call_all_shows_outbound_with_direction(rec):
    ctx, sb = _render_ctx(ROWS)
    dashboard._render_last_call(ctx, None, "all")
    assert "appels" in _tables(sb) and "vw_appels_clients" not in _tables(sb)
    assert rec.subheaders == ["🕒 Dernier appel – Tous les clients"]
    label, value, delta = rec.metrics[0]
    assert label == "🕒 Dernier appel"
    assert value == "12 décembre 2026 à 14:40:00"
    assert delta == "Pizzeria • +15149474976 • Sortant"
    assert "Sortant" in rec.captions[0] and "Terminé" in rec.captions[0]


def test_render_last_call_inbound_english(rec):
    rec.session_state = {"ui_lang": "en"}
    ctx, sb = _render_ctx(ROWS, "en")
    dashboard._render_last_call(ctx, None, "inbound")
    filters = [c for c in sb.calls if c[0] == "appels" and c[1] == "filters"][0][2]
    assert ("or_", "direction.eq.inbound,direction.is.null") in filters
    assert rec.subheaders == ["🕒 Last inbound call – All clients"]
    _label, _value, delta = rec.metrics[0]
    assert delta == "Telnek Développement • +15145550002 • Inbound"
    assert "Abandoned" in rec.captions[0]


def test_render_last_call_respects_period_start(rec):
    ctx, sb = _render_ctx(ROWS)
    start = datetime(2026, 12, 12, 19, 30, tzinfo=timezone.utc)
    dashboard._render_last_call(ctx, start, "outbound")
    filters = [c for c in sb.calls if c[0] == "appels" and c[1] == "filters"][0][2]
    assert ("eq", "direction", "outbound") in filters
    assert ("gte", "started_at", start.isoformat()) in filters


def test_render_last_call_unknown_client_falls_back_to_id(rec):
    ctx, sb = _render_ctx([ROWS[3]])
    dashboard._render_last_call(ctx, None, "all")
    assert rec.metrics[0][2] == "c3 • +15145550003 • Sortant"
    assert "Manqué" in rec.captions[0]


def test_render_last_call_none(rec):
    ctx, sb = _render_ctx([])
    dashboard._render_last_call(ctx, None, "outbound")
    assert rec.infos == ["Aucun appel enregistré pour le moment."]
    assert rec.metrics == []


def test_fetch_period_calls_paginates_and_attaches_names():
    many = []
    for i in range(2300):
        many.append(
            {
                "id": str(i),
                "client_id": "c1" if i % 2 else "c2",
                "direction": "outbound" if i % 3 == 0 else (None if i % 3 == 1 else "inbound"),
                "started_at": f"2026-12-12T{i % 24:02d}:00:00+00:00",
                "status": "completed",
            }
        )
    ctx, sb = _ctx(many)
    rows = dashboard._fetch_period_calls(ctx, None, "all")
    assert len(rows) == 2300
    ranges = [c[3] for c in sb.calls if c[0] == "appels" and c[1] == "filters"]
    assert ranges == [(0, 999), (1000, 1999), (2000, 2999)]
    assert {r["company_name"] for r in rows} == {"Telnek Développement", "Pizzeria"}
    assert "vw_appels_clients" not in _tables(sb)

    ctx, sb = _ctx(many)
    outbound = dashboard._fetch_period_calls(ctx, None, "outbound")
    assert len(outbound) == len([r for r in many if r["direction"] == "outbound"])
    assert all(r["direction"] == "outbound" for r in outbound)

    ctx, sb = _ctx(many)
    inbound = dashboard._fetch_period_calls(ctx, None, "inbound")
    assert len(inbound) + len(outbound) == 2300
    assert all(r["direction"] == "inbound" for r in inbound)


def test_render_period_stats_outbound_table_uses_company_names(rec, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "render_client_stats_kpis",
        lambda **kw: rec.metrics.append(("kpi_total", kw["total"], None)),
    )
    ctx, sb = _render_ctx(ROWS)
    dashboard._render_period_stats(ctx, None, "outbound")
    assert ("kpi_total", 2, None) in rec.metrics
    table = rec.frames[0]
    assert set(table["Client"]) == {"Pizzeria", "c3", "TOTAL"}
    assert "vw_appels_clients" not in _tables(sb)


def test_translations_have_new_keys_in_both_languages():
    for key in (
        "last_call_global_all",
        "last_call_global_inbound",
        "last_call_global_outbound",
        "last_call_metric_all",
        "last_call_metric_inbound",
        "last_call_metric_outbound",
        "status_label_missed",
    ):
        assert key in TRANSLATIONS["fr"] and key in TRANSLATIONS["en"]


# --- auto-refresh of 'Dernier appel' (AME-31) --------------------------------

def test_last_call_auto_refresh_interval_is_20_seconds():
    assert dashboard._LAST_CALL_REFRESH_SECONDS == 20


def test_last_call_auto_wrapper_recomputes_period_start():
    import inspect

    # The fragment reruns on its own timer, so it must derive the period
    # start itself instead of reusing a value captured by the page.
    source = inspect.getsource(dashboard._render_last_call_auto)
    assert "start = period_start(period, datetime.now(timezone.utc))" in source
    assert "_render_last_call(ctx, start, direction)" in source


def test_dashboard_page_links_last_call_refresh_to_toggle():
    import inspect

    source = inspect.getsource(dashboard.render_dashboard_page)
    assert "if auto_refresh:" in source
    assert "_render_last_call_auto(ctx, period, direction)" in source
    assert "_render_last_call(ctx, start, direction)" in source
    fragment_source = inspect.getsource(dashboard)
    assert "@st.fragment(run_every=timedelta(seconds=_LAST_CALL_REFRESH_SECONDS))" in fragment_source


def test_auto_refresh_label_mentions_last_call():
    assert "dernier appel (20 s)" in TRANSLATIONS["fr"]["auto_refresh"]
    assert "last call (20 s)" in TRANSLATIONS["en"]["auto_refresh"]
    assert "seulement" not in TRANSLATIONS["fr"]["auto_refresh"]
