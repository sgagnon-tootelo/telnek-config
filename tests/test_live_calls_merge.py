
from datetime import datetime, timedelta, timezone

import pytest

from dashboard_data import (
    LIVE_OUTBOUND_STATUSES,
    direction_label,
    merge_live_calls,
    outbound_live_start,
    parse_timestamp,
)
from i18n import TRANSLATIONS

NOW = datetime(2026, 12, 12, 19, 30, tzinfo=timezone.utc)  # 14:30 Montreal


def _view(id_, client, number, started, **extra):
    row = {
        "id": id_,
        "client_id": client,
        "company_name": client.upper(),
        "call_date": "2026-12-12",
        "call_time": "14:00",
        "caller_number": number,
        "started_at": started,
    }
    row.update(extra)
    return row


def _out(id_, client, number, status="answered", started=None, **extra):
    row = {
        "id": id_,
        "client_id": client,
        "to_number": number,
        "status": status,
        "appel_id": None,
        "started_at": started,
        "answered_at": None,
        "dispatched_at": None,
        "created_at": started,
    }
    row.update(extra)
    return row


def _t(lang):
    return lambda key, **kw: TRANSLATIONS[lang][key].format(**kw) if kw else TRANSLATIONS[lang][key]


def test_live_outbound_statuses_match_schema():
    assert LIVE_OUTBOUND_STATUSES == ("dispatching", "dialing", "answered")


def test_inbound_only_live_calls_are_marked_inbound():
    rows = merge_live_calls(
        [_view("a1", "telnekdev", "+15145550001", "2026-12-12T19:20:00+00:00")],
        [],
        now=NOW,
    )
    assert len(rows) == 1
    assert rows[0]["direction"] == "inbound"
    assert rows[0]["company_name"] == "TELNEKDEV"
    assert rows[0]["caller_number"] == "+15145550001"


def test_none_inputs_give_empty_list():
    assert merge_live_calls(None, None, now=NOW) == []


def test_outbound_only_live_calls_are_mapped_to_display_fields():
    rows = merge_live_calls(
        [],
        [
            _out(
                "o1",
                "telnekdev",
                "+15149474976",
                status="dialing",
                started="2026-12-12T19:25:10.123456+00:00",
                appel_id="app-1",
            )
        ],
        {"telnekdev": "Telnek Developpement"},
        now=NOW,
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["direction"] == "outbound"
    assert row["company_name"] == "Telnek Developpement"
    assert row["caller_number"] == "+15149474976"
    assert row["call_date"] == "2026-12-12"
    assert row["call_time"] == "14:25"  # America/Montreal, HH24:MI like the view
    assert parse_timestamp(row["started_at"]) == datetime(
        2026, 12, 12, 19, 25, 10, 123456, tzinfo=timezone.utc
    )
    assert row["id"] == "app-1"


def test_outbound_company_falls_back_to_client_id():
    rows = merge_live_calls(
        [],
        [_out("o1", "telnekdev", "+15149474976", started="2026-12-12T19:25:00Z")],
        {},
        now=NOW,
    )
    assert rows[0]["company_name"] == "telnekdev"


def test_outbound_start_falls_back_through_timestamps():
    row = _out("o1", "c", "+1514", started=None, dispatched_at="2026-12-12T19:10:00Z")
    assert outbound_live_start(row) == datetime(2026, 12, 12, 19, 10, tzinfo=timezone.utc)
    row["answered_at"] = "2026-12-12T19:11:00Z"
    assert outbound_live_start(row) == datetime(2026, 12, 12, 19, 11, tzinfo=timezone.utc)
    row["started_at"] = "2026-12-12T19:09:00Z"
    assert outbound_live_start(row) == datetime(2026, 12, 12, 19, 9, tzinfo=timezone.utc)


@pytest.mark.parametrize("status", ["dispatching", "dialing", "answered"])
def test_live_outbound_statuses_are_included(status):
    rows = merge_live_calls(
        [], [_out("o1", "c", "+15145550002", status=status, started="2026-12-12T19:28:00Z")], now=NOW
    )
    assert [r["direction"] for r in rows] == ["outbound"]


@pytest.mark.parametrize(
    "status",
    ["queued", "completed", "voicemail", "no_answer", "busy", "failed", "cancelled", "blocked"],
)
def test_non_live_outbound_statuses_are_excluded(status):
    rows = merge_live_calls(
        [], [_out("o1", "c", "+15145550002", status=status, started="2026-12-12T19:28:00Z")], now=NOW
    )
    assert rows == []


def test_outbound_older_than_90_minutes_is_excluded():
    old = (NOW - timedelta(minutes=91)).isoformat()
    recent = (NOW - timedelta(minutes=89)).isoformat()
    rows = merge_live_calls(
        [],
        [
            _out("old", "c", "+15145550003", started=old),
            _out("new", "c", "+15145550004", started=recent),
        ],
        now=NOW,
    )
    assert [r["caller_number"] for r in rows] == ["+15145550004"]


def test_mixed_inbound_and_outbound_sorted_newest_first():
    view = [
        _view("a1", "in1", "+15145550001", "2026-12-12T19:10:00+00:00"),
        _view("a2", "in2", "+15145550002", "2026-12-12T19:00:00+00:00"),
    ]
    outbound = [
        _out("o1", "out1", "+15145550003", started="2026-12-12T19:20:00Z"),
        _out("o2", "out2", "+15145550004", status="dispatching", started="2026-12-12T19:05:00Z"),
    ]
    rows = merge_live_calls(view, outbound, now=NOW)
    assert [r["client_id"] for r in rows] == ["out1", "in1", "out2", "in2"]
    assert [r["direction"] for r in rows] == ["outbound", "inbound", "outbound", "inbound"]


def test_dedup_when_outbound_appel_id_is_in_view():
    view = [_view("app-9", "telnekdev", "+15140000000", "2026-12-12T19:20:00+00:00")]
    outbound = [
        _out("o1", "telnekdev", "+15149474976", started="2026-12-12T19:20:00Z", appel_id="app-9")
    ]
    rows = merge_live_calls(view, outbound, now=NOW)
    assert len(rows) == 1
    assert rows[0]["id"] == "app-9"


def test_dedup_when_same_client_and_number_in_view_despite_format():
    view = [_view("app-1", "telnekdev", "514 947-4976", "2026-12-12T19:20:00+00:00")]
    outbound = [
        _out("o1", "telnekdev", "+15149474976", started="2026-12-12T19:20:00Z"),
        _out("o2", "other", "+15149474976", started="2026-12-12T19:21:00Z"),
    ]
    rows = merge_live_calls(view, outbound, now=NOW)
    # Same number for another client is a different call and stays visible.
    assert sorted(r["client_id"] for r in rows) == ["other", "telnekdev"]


def test_duplicate_outbound_rows_are_collapsed():
    outbound = [
        _out("o1", "c", "+15145550005", started="2026-12-12T19:20:00Z"),
        _out("o1", "c", "+15145550005", started="2026-12-12T19:20:00Z"),
    ]
    assert len(merge_live_calls([], outbound, now=NOW)) == 1


def test_view_direction_is_preserved_when_present():
    rows = merge_live_calls(
        [_view("a1", "c", "+1514", "2026-12-12T19:20:00Z", direction="outbound")], [], now=NOW
    )
    assert rows[0]["direction"] == "outbound"


def test_direction_labels_fr_and_en():
    assert direction_label("inbound", _t("fr")) == "Entrant"
    assert direction_label("outbound", _t("fr")) == "Sortant"
    assert direction_label("inbound", _t("en")) == "Inbound"
    assert direction_label("outbound", _t("en")) == "Outbound"
    assert direction_label(None, _t("fr")) == "Entrant"
    assert TRANSLATIONS["fr"]["col_direction"] == "Direction"
    assert TRANSLATIONS["en"]["col_direction"] == "Direction"


def test_parse_timestamp_handles_z_offsets_and_invalid():
    assert parse_timestamp("2026-12-12T19:20:00Z") == datetime(2026, 12, 12, 19, 20, tzinfo=timezone.utc)
    assert parse_timestamp("2026-12-12T14:20:00-05:00") == datetime(2026, 12, 12, 19, 20, tzinfo=timezone.utc)
    assert parse_timestamp("2026-12-12T19:20:00") == datetime(2026, 12, 12, 19, 20, tzinfo=timezone.utc)
    assert parse_timestamp(None) is None
    assert parse_timestamp("garbage") is None


# --- dashboard fetch helpers (never crash the Dashboard) ---------------------
from types import SimpleNamespace

from views import dashboard as dashboard_view


class _Query:
    def __init__(self, data=None, error=None):
        self.data = data
        self.error = error
        self.calls = []

    def select(self, *a):
        return self

    def in_(self, column, values):
        self.calls.append((column, tuple(values)))
        return self

    def gte(self, *a):
        return self

    def execute(self):
        if self.error:
            raise self.error
        return SimpleNamespace(data=self.data)


class _Supabase:
    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return self.tables[name]


def test_fetch_live_outbound_calls_filters_live_statuses():
    q = _Query(data=[{"id": "o1", "status": "dialing"}])
    ctx = SimpleNamespace(supabase=_Supabase({"outbound_calls": q}))
    rows = dashboard_view._fetch_live_outbound_calls(ctx, NOW - timedelta(minutes=90))
    assert rows == [{"id": "o1", "status": "dialing"}]
    assert ("status", ("dispatching", "dialing", "answered")) in q.calls


def test_fetch_live_outbound_calls_returns_empty_on_error():
    q = _Query(error=RuntimeError("relation outbound_calls does not exist"))
    ctx = SimpleNamespace(supabase=_Supabase({"outbound_calls": q}))
    assert dashboard_view._fetch_live_outbound_calls(ctx, NOW) == []


def test_fetch_client_names_maps_and_survives_errors():
    q = _Query(data=[{"id": "telnekdev", "company_name": "Telnek"}])
    ctx = SimpleNamespace(supabase=_Supabase({"clients": q}))
    assert dashboard_view._fetch_client_names(ctx, {"telnekdev"}) == {"telnekdev": "Telnek"}
    bad = SimpleNamespace(supabase=_Supabase({"clients": _Query(error=RuntimeError("x"))}))
    assert dashboard_view._fetch_client_names(bad, {"telnekdev"}) == {}
    assert dashboard_view._fetch_client_names(bad, set()) == {}
