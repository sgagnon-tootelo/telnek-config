"""Global admin dashboard page."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

from app_context import AppContext
from call_metrics import aggregate_call_metrics
from dashboard_data import (
    DIRECTION_FILTERS,
    LIVE_OUTBOUND_STATUSES,
    attach_company_names,
    direction_label,
    direction_query_filter,
    format_call_moment,
    last_call_heading_keys,
    live_duration,
    merge_live_calls,
    period_start,
    status_label,
    summarize_calls,
)
from i18n import get_ui_lang
from ui.metrics_display import render_client_stats_kpis

_CALL_COLUMNS = (
    "client_id, status, duration_seconds, "
    "appointment_booked, appointment_confirmed, appointment_cancelled, "
    "transfer_attempted, transfer_success, message_taken, "
    "estimated_cost_usd, latency_metrics, started_at, direction"
)

_LAST_CALL_COLUMNS = "id, client_id, started_at, caller_number, status, direction"


def render_dashboard_page(ctx: AppContext) -> None:
    t = ctx.t_fn
    st.subheader(t("global_dashboard"))

    auto_refresh = st.toggle(t("auto_refresh"), value=True, key="global_refresh_top")
    if auto_refresh:
        _render_live_calls_auto(ctx)
    else:
        _render_live_calls(ctx)

    st.divider()
    period = st.radio(
        t("period_label"),
        options=["today", "7d", "all"],
        index=2,
        format_func=lambda key: t(f"period_{key}"),
        horizontal=True,
        key="global_period",
    )
    direction = st.radio(
        t("direction_filter"),
        options=list(DIRECTION_FILTERS),
        index=0,
        format_func=lambda key: t(f"direction_filter_{key}"),
        horizontal=True,
        key="global_direction",
    )
    start = period_start(period, datetime.now(timezone.utc))
    if auto_refresh:
        _render_last_call_auto(ctx, period, direction)
    else:
        _render_last_call(ctx, start, direction)
    st.divider()
    st.subheader(t("cumulative_stats"))
    _render_period_stats(ctx, start, direction)


@st.fragment(run_every=timedelta(seconds=5))
def _render_live_calls_auto(ctx: AppContext) -> None:
    _render_live_calls(ctx)


_LAST_CALL_REFRESH_SECONDS = 20


@st.fragment(run_every=timedelta(seconds=_LAST_CALL_REFRESH_SECONDS))
def _render_last_call_auto(
    ctx: AppContext, period: str, direction: str = "all"
) -> None:
    """Refresh 'Dernier appel' every 20 s while auto-refresh is on.

    The period and direction are passed from the page: changing a filter
    reruns the whole script, so the section updates immediately. On timer
    reruns the period start is recomputed, so 'today' stays correct.
    """
    start = period_start(period, datetime.now(timezone.utc))
    _render_last_call(ctx, start, direction)


def _fetch_live_outbound_calls(ctx: AppContext, since: datetime) -> list[dict]:
    """Active outbound_calls (dispatching, dialing, answered) since since.

    Never raises: if the table is missing or the query fails, returns [].
    """
    try:
        response = (
            ctx.supabase.table("outbound_calls")
            .select(
                "id, client_id, to_number, status, appel_id, "
                "started_at, answered_at, dispatched_at, created_at"
            )
            .in_("status", list(LIVE_OUTBOUND_STATUSES))
            .gte("updated_at", since.isoformat())
            .execute()
        )
        return list(response.data or [])
    except Exception:
        return []


def _fetch_client_names(ctx: AppContext, client_ids: set[str]) -> dict[str, str]:
    """company_name by client id; empty dict on failure (fallback = client_id)."""
    if not client_ids:
        return {}
    try:
        response = (
            ctx.supabase.table("clients")
            .select("id, company_name")
            .in_("id", sorted(client_ids))
            .execute()
        )
        return {
            str(row["id"]): row["company_name"]
            for row in response.data or []
            if row.get("id") is not None and row.get("company_name")
        }
    except Exception:
        return {}


def _render_live_calls(ctx: AppContext) -> None:
    t = ctx.t_fn
    since = datetime.now(timezone.utc) - timedelta(minutes=90)
    response = (
        ctx.supabase.table("vw_appels_clients")
        .select(
            "id, client_id, company_name, call_date, call_time, caller_number, started_at"
        )
        .eq("status", "in_progress")
        .gte("started_at", since.isoformat())
        .order("started_at", desc=True)
        .execute()
    )
    view_rows = response.data or []
    outbound_rows = _fetch_live_outbound_calls(ctx, since)
    client_names = _fetch_client_names(
        ctx, {str(r.get("client_id")) for r in outbound_rows if r.get("client_id")}
    )
    rows = merge_live_calls(view_rows, outbound_rows, client_names)
    st.metric(t("live_calls_total"), len(rows))
    if not rows:
        st.info(t("live_calls_none"))
        return

    now = datetime.now(timezone.utc)
    frame = pd.DataFrame(rows)
    started = pd.to_datetime(frame["started_at"], utc=True, errors="coerce")
    labels = [
        ("short", False) if pd.isna(value) else live_duration(value.to_pydatetime(), now)
        for value in started
    ]
    frame[t("col_duration")] = [
        t("less_than_minute") if kind == "short" else t("duration_live", duration=kind)
        for kind, _long in labels
    ]
    frame["_long"] = [is_long for _kind, is_long in labels]
    if "direction" not in frame.columns:
        frame["direction"] = "inbound"
    frame[t("col_direction")] = [
        direction_label(value, t) for value in frame["direction"].fillna("inbound")
    ]
    display = frame.rename(
        columns={
            "company_name": t("col_client"),
            "call_date": t("col_date"),
            "call_time": t("col_time"),
            "caller_number": t("col_caller"),
        }
    )[
        [
            t("col_client"),
            t("col_direction"),
            t("col_date"),
            t("col_time"),
            t("col_caller"),
            t("col_duration"),
            "_long",
        ]
    ].reset_index(drop=True)
    flags = display["_long"].tolist()
    visible = display.drop(columns=["_long"])

    def _paint(row: pd.Series) -> list[str]:
        color = "background-color: #d4edda" if flags[row.name] else ""
        return [color] * len(row)

    st.dataframe(
        visible.style.apply(_paint, axis=1),
        use_container_width=True,
        hide_index=True,
    )


def _apply_direction_filter(query, direction: str):
    """Restrict a public.appels query to inbound (incl. legacy NULL) or outbound."""
    spec = direction_query_filter(direction)
    if spec is None:
        return query
    if spec[0] == "or_":
        return query.or_(spec[1])
    return query.eq("direction", spec[1])


def _names_for_rows(ctx: AppContext, rows: list[dict]) -> dict[str, str]:
    return _fetch_client_names(
        ctx, {str(r.get("client_id")) for r in rows if r.get("client_id") is not None}
    )


def _render_last_call(
    ctx: AppContext, start: datetime | None, direction: str = "all"
) -> None:
    t = ctx.t_fn
    heading_key, metric_key = last_call_heading_keys(direction)
    st.subheader(t(heading_key))
    # public.appels holds inbound AND outbound calls (vw_appels_clients is inbound only).
    query = (
        ctx.supabase.table("appels")
        .select(_LAST_CALL_COLUMNS)
        .order("started_at", desc=True)
        .limit(1)
    )
    query = _apply_direction_filter(query, direction)
    if start is not None:
        query = query.gte("started_at", start.isoformat())
    response = query.execute()
    if not response.data:
        st.info(t("no_calls_yet"))
        return
    last = attach_company_names(response.data[:1], _names_for_rows(ctx, response.data[:1]))[0]
    moment = pd.to_datetime(last["started_at"], utc=True).to_pydatetime()
    lang = get_ui_lang(st.session_state)
    call_direction = direction_label(last.get("direction"), t)
    st.metric(
        label=t(metric_key),
        value=format_call_moment(moment, lang),
        delta=(
            f"{last.get('company_name') or '—'} • "
            f"{last.get('caller_number') or '—'} • {call_direction}"
        ),
    )
    st.caption(
        f"**{t('col_direction')} :** {call_direction}  \n"
        f"**{t('status')} :** {status_label(last.get('status'), t)}"
    )


def _fetch_period_calls(
    ctx: AppContext, start: datetime | None, direction: str = "all"
) -> list[dict]:
    """Page through public.appels (inbound + outbound) so totals are not cut
    at the API row limit, then attach company_name from public.clients."""
    page_size = 1000
    offset = 0
    rows: list[dict] = []
    while True:
        query = (
            ctx.supabase.table("appels")
            .select(_CALL_COLUMNS)
            .order("started_at")
        )
        query = _apply_direction_filter(query, direction)
        if start is not None:
            query = query.gte("started_at", start.isoformat())
        batch = query.range(offset, offset + page_size - 1).execute().data or []
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return attach_company_names(rows, _names_for_rows(ctx, rows))


def _render_period_stats(
    ctx: AppContext, start: datetime | None, direction: str = "all"
) -> None:
    t = ctx.t_fn
    frame = pd.DataFrame(_fetch_period_calls(ctx, start, direction))
    summary = summarize_calls(frame)
    if summary["total"] == 0:
        st.info(t("no_stats"))
        return

    total = summary["total"]
    booked = summary["booked"]
    confirmed = summary["confirmed"]
    cancelled = summary["cancelled"]
    abandoned = summary["abandoned"]
    transferred = summary["transferred"]
    pourcent_rdv = (booked / total * 100) if total else 0.0
    taux_abandon = (abandoned / total * 100) if total else 0.0
    taux_confirmation = (
        confirmed / (confirmed + cancelled) * 100 if (confirmed + cancelled) else 0.0
    )
    metrics_summary = aggregate_call_metrics(frame) if ctx.is_admin else None
    render_client_stats_kpis(
        t_fn=t,
        total=total,
        completes=summary["completed"],
        booked=booked,
        confirmed=confirmed,
        cancelled=cancelled,
        duree_moy=summary["avg_duration_s"],
        pourcent_rdv=pourcent_rdv,
        appels_abandonnes=abandoned,
        taux_abandon=taux_abandon,
        taux_confirmation=taux_confirmation,
        transferred=transferred,
        transferred_success=summary["transferred_success"],
        messages_pris=summary["messages"],
        metrics_summary=metrics_summary,
        is_admin=ctx.is_admin,
    )

    clients = summary["clients"].rename(
        columns={
            "company_name": t("col_client"),
            "total": t("col_total"),
            "completed": t("col_completed"),
            "abandoned": t("col_abandoned"),
            "booked": t("col_appointments"),
            "transferred": t("col_transfers"),
            "messages": t("col_messages"),
            "avg_duration_s": t("col_avg_sec"),
        }
    )
    show = [
        t("col_client"),
        t("col_total"),
        t("col_completed"),
        t("col_abandoned"),
        t("col_appointments"),
        t("col_transfers"),
        t("col_messages"),
        t("col_avg_sec"),
    ]
    table = clients[show].copy()
    table.loc[len(table)] = [
        t("col_total_row"),
        total,
        summary["completed"],
        abandoned,
        booked,
        transferred,
        summary["messages"],
        summary["avg_duration_s"],
    ]
    st.dataframe(table, use_container_width=True, hide_index=True)
