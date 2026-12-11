"""Section « Appels sortants automatisés » de la page Configuration (AME-10).

Visible pour les admins et pour chaque client (son propre compte seulement :
toutes les requêtes filtrent par ctx.selected_client_id). Les heures CRTC, le
consentement et la liste « ne pas appeler » sont appliqués côté serveur
(fonction SQL outbound_claim_due + Edge Function outbound-dispatch).
"""

from __future__ import annotations

from datetime import time as dtime
from typing import Any

import pandas as pd
import streamlit as st

from app_context import AppContext
from outbound_store import (
    CONSENT_TYPES,
    LANGUAGES,
    RECURRENCE_OPTIONS,
    fetch_campaign,
    fetch_campaign_member_ids,
    fetch_recent_calls,
    fetch_recipients,
    normalize_recipient_rows,
    parse_recipients_csv,
    queue_test_call,
    save_campaign,
    save_recipients,
    trigger_dispatch,
)

EDITOR_COLUMNS = [
    "id",
    "display_name",
    "phone_e164",
    "language",
    "preferred_channel",
    "consent_type",
    "consent_source",
    "in_campaign",
    "do_not_contact",
    "active",
    "notes",
]
WEEKDAY_ISO = [1, 2, 3, 4, 5, 6, 7]


def _parse_time(value: Any, default: dtime) -> dtime:
    if isinstance(value, dtime):
        return value
    try:
        parts = str(value).split(":")
        return dtime(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError):
        return default


def _error_label(t, code: str) -> str:
    key = f"outbound_err_{code}"
    label = t(key)
    return code if label == key else label


def render_outbound_section(ctx: AppContext) -> None:
    t = ctx.t_fn
    client_id = ctx.selected_client_id

    try:
        campaign = fetch_campaign(ctx.supabase, client_id)
        recipients = fetch_recipients(ctx.supabase, client_id)
    except Exception:
        # Tables pas encore créées (migration non appliquée) : rien n'est écrit.
        st.info(t("outbound_not_ready"))
        return

    st.caption(t("outbound_intro"))
    st.caption(t("outbound_legal_hours"))
    _render_campaign_form(ctx, campaign)
    campaign = fetch_campaign(ctx.supabase, client_id) or campaign
    member_ids = fetch_campaign_member_ids(ctx.supabase, (campaign or {}).get("id"))
    st.divider()
    _render_recipients_editor(ctx, recipients, campaign, member_ids)
    st.divider()
    _render_csv_import(ctx, recipients, campaign)
    st.divider()
    _render_call_now(ctx, recipients, campaign)
    st.divider()
    _render_history(ctx, recipients)


def _render_campaign_form(ctx: AppContext, campaign: dict[str, Any] | None) -> None:
    t = ctx.t_fn
    client_id = ctx.selected_client_id
    c = campaign or {}
    with st.form(f"outbound_campaign_{client_id}"):
        col1, col2 = st.columns(2)
        with col1:
            enabled = st.toggle(t("outbound_enabled"), value=bool(c.get("enabled", False)))
            st.selectbox(
                t("outbound_call_type"),
                options=["courtesy"],
                format_func=lambda v: t(f"outbound_type_{v}"),
            )
            st.caption(t("outbound_type_rdv_soon"))
            st.selectbox(
                t("outbound_channel"),
                options=["call"],
                format_func=lambda v: t(f"outbound_channel_{v}"),
            )
            st.caption(t("outbound_channel_soon"))
            purpose = st.text_input(
                t("outbound_purpose"),
                value=c.get("purpose") or t("outbound_purpose_default"),
                help=t("outbound_purpose_help"),
            )
        with col2:
            days = st.multiselect(
                t("outbound_days"),
                options=WEEKDAY_ISO,
                default=list(c.get("days_of_week") or [1, 2, 3, 4, 5]),
                format_func=lambda d: t(f"weekday_{d - 1}"),
            )
            wcol1, wcol2 = st.columns(2)
            window_start = wcol1.time_input(
                t("outbound_window_start"),
                value=_parse_time(c.get("window_start"), dtime(10, 0)),
                step=900,
            )
            window_end = wcol2.time_input(
                t("outbound_window_end"),
                value=_parse_time(c.get("window_end"), dtime(17, 0)),
                step=900,
            )
            rec_keys = list(RECURRENCE_OPTIONS)
            current_rec = next(
                (k for k, v in RECURRENCE_OPTIONS.items() if v == c.get("recurrence_days")),
                "once",
            )
            recurrence = st.selectbox(
                t("outbound_recurrence"),
                options=rec_keys,
                index=rec_keys.index(current_rec),
                format_func=lambda v: t(f"outbound_recurrence_{v}"),
            )
            retry = st.toggle(
                t("outbound_retry"), value=int(c.get("max_attempts") or 2) >= 2
            )
            retry_delay = st.number_input(
                t("outbound_retry_delay"),
                min_value=15,
                max_value=2880,
                step=15,
                value=int(c.get("retry_delay_minutes") or 120),
            )
            daily_cap = st.number_input(
                t("outbound_daily_cap"),
                min_value=1,
                max_value=500,
                value=int(c.get("daily_cap") or 50),
            )
        require_consent = st.toggle(
            t("outbound_require_consent"),
            value=bool(c.get("require_consent", True)),
            disabled=not ctx.is_admin,
            help=t("outbound_require_consent_help"),
        )
        submitted = st.form_submit_button(t("outbound_save_campaign"), type="secondary")
    if submitted:
        if not days or window_start >= window_end:
            st.error(t("outbound_err_window"))
            return
        try:
            save_campaign(
                ctx.supabase,
                client_id,
                {
                    "call_type": "courtesy",
                    "channel": "call",
                    "name": t("outbound_type_courtesy"),
                    "enabled": enabled,
                    "purpose": purpose.strip() or t("outbound_purpose_default"),
                    "days_of_week": sorted(days),
                    "window_start": window_start.strftime("%H:%M"),
                    "window_end": window_end.strftime("%H:%M"),
                    "recurrence_days": RECURRENCE_OPTIONS[recurrence],
                    "max_attempts": 2 if retry else 1,
                    "retry_delay_minutes": int(retry_delay),
                    "daily_cap": int(daily_cap),
                    "require_consent": require_consent if ctx.is_admin else bool(c.get("require_consent", True)),
                    "created_by": st.session_state.get("user_email"),
                },
            )
            st.success(t("outbound_campaign_saved"))
            st.rerun()
        except Exception as exc:
            st.error(t("outbound_error", error=exc))


def _render_recipients_editor(
    ctx: AppContext,
    recipients: list[dict[str, Any]],
    campaign: dict[str, Any] | None,
    member_ids: set[str],
) -> None:
    t = ctx.t_fn
    client_id = ctx.selected_client_id
    st.markdown(f"**{t('outbound_recipients_title')}**")
    st.caption(t("outbound_recipients_caption"))
    rows = [
        {**{k: r.get(k) for k in EDITOR_COLUMNS}, "in_campaign": str(r.get("id")) in member_ids}
        for r in recipients
    ]
    df = pd.DataFrame(rows, columns=EDITOR_COLUMNS) if rows else pd.DataFrame(columns=EDITOR_COLUMNS)
    df["delete"] = False
    edited = st.data_editor(
        df,
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        column_order=[*EDITOR_COLUMNS[1:], "delete"],
        column_config={
            "display_name": st.column_config.TextColumn(t("outbound_col_name"), width="medium"),
            "phone_e164": st.column_config.TextColumn(
                t("outbound_col_phone"), help=t("outbound_col_phone_help"), width="medium"
            ),
            "language": st.column_config.SelectboxColumn(
                t("outbound_col_language"), options=list(LANGUAGES), default="fr-CA"
            ),
            "preferred_channel": st.column_config.SelectboxColumn(
                t("outbound_col_channel"), options=["call"], default="call",
                help=t("outbound_channel_soon"),
            ),
            "consent_type": st.column_config.SelectboxColumn(
                t("outbound_col_consent"), options=list(CONSENT_TYPES), default="none",
                help=t("outbound_col_consent_help"),
            ),
            "consent_source": st.column_config.TextColumn(t("outbound_col_consent_source")),
            "in_campaign": st.column_config.CheckboxColumn(t("outbound_col_in_campaign"), default=True),
            "do_not_contact": st.column_config.CheckboxColumn(
                t("outbound_col_dnc"), default=False, help=t("outbound_col_dnc_help")
            ),
            "active": st.column_config.CheckboxColumn(t("outbound_col_active"), default=True),
            "notes": st.column_config.TextColumn(t("outbound_col_notes")),
            "delete": st.column_config.CheckboxColumn(t("contacts_col_delete"), default=False),
        },
        key=f"outbound_recipients_{client_id}",
    )
    if st.button(t("outbound_save_recipients"), key=f"outbound_save_recipients_{client_id}"):
        raw = [
            r for r in edited.fillna("").to_dict(orient="records")
            if str(r.get("delete")).lower() not in ("true", "1")
        ]
        valid, errors = normalize_recipient_rows(raw)
        if errors:
            for err in errors:
                st.error(
                    t("outbound_row_error", row=err["row"], phone=err["phone"],
                      error=_error_label(t, err["error"]))
                )
            return
        try:
            save_recipients(
                ctx.supabase,
                client_id,
                valid,
                existing_ids={str(r["id"]) for r in recipients},
                campaign_id=(campaign or {}).get("id"),
            )
            st.success(t("outbound_recipients_saved", count=len(valid)))
            if not campaign:
                st.info(t("outbound_save_campaign_first"))
            st.rerun()
        except Exception as exc:
            st.error(t("outbound_error", error=exc))


def _render_csv_import(
    ctx: AppContext, recipients: list[dict[str, Any]], campaign: dict[str, Any] | None
) -> None:
    t = ctx.t_fn
    client_id = ctx.selected_client_id
    st.markdown(f"**{t('outbound_csv_title')}**")
    st.caption(t("outbound_csv_caption"))
    upload = st.file_uploader(
        t("outbound_csv_upload"), type=["csv"], key=f"outbound_csv_{client_id}"
    )
    if upload is None:
        return
    valid, errors = parse_recipients_csv(
        upload.getvalue(), existing_phones={r["phone_e164"] for r in recipients}
    )
    if errors:
        st.warning(t("outbound_csv_errors", count=len(errors)))
        st.dataframe(
            pd.DataFrame(
                [{**e, "error": _error_label(t, e["error"])} for e in errors]
            ),
            hide_index=True,
            use_container_width=True,
        )
    if not valid:
        return
    st.dataframe(
        pd.DataFrame(valid)[["display_name", "phone_e164", "language", "consent_type", "notes"]],
        hide_index=True,
        use_container_width=True,
    )
    if st.button(
        t("outbound_csv_import", count=len(valid)), type="primary", key=f"outbound_csv_go_{client_id}"
    ):
        try:
            save_recipients(
                ctx.supabase,
                client_id,
                valid,
                existing_ids=set(),  # import : ajoute seulement, ne supprime rien
                campaign_id=(campaign or {}).get("id"),
            )
            st.success(t("outbound_recipients_saved", count=len(valid)))
            st.rerun()
        except Exception as exc:
            st.error(t("outbound_error", error=exc))


def _render_call_now(
    ctx: AppContext, recipients: list[dict[str, Any]], campaign: dict[str, Any] | None
) -> None:
    t = ctx.t_fn
    client_id = ctx.selected_client_id
    st.markdown(f"**{t('outbound_call_now_title')}**")
    st.caption(t("outbound_call_now_caption"))
    callable_ = [r for r in recipients if r.get("active") and not r.get("do_not_contact")]
    if not callable_:
        st.info(t("outbound_call_now_empty"))
        return
    choice = st.selectbox(
        t("outbound_call_now_who"),
        options=callable_,
        format_func=lambda r: f"{r.get('display_name') or '—'} ({r['phone_e164'][:-4]}••••)",
        key=f"outbound_call_now_who_{client_id}",
    )
    confirm = st.checkbox(t("outbound_call_now_confirm"), key=f"outbound_call_now_ok_{client_id}")
    if st.button(
        t("outbound_call_now_button"), type="primary", disabled=not confirm,
        key=f"outbound_call_now_btn_{client_id}",
    ):
        try:
            call_id = queue_test_call(
                ctx.supabase,
                client_id,
                choice,
                requested_by=st.session_state.get("user_email"),
                purpose=(campaign or {}).get("purpose"),
            )
        except ValueError as exc:
            st.error(_error_label(t, str(exc)))
            return
        except Exception as exc:
            st.error(t("outbound_error", error=exc))
            return
        token = st.secrets.get("OUTBOUND_DISPATCH_TOKEN")
        if not token:
            st.info(t("outbound_call_now_queued"))
            return
        try:
            result = trigger_dispatch(st.secrets["SUPABASE_URL"], token, call_id)
        except Exception as exc:
            st.warning(t("outbound_call_now_queued_err", error=exc))
            return
        launched = [x for x in result.get("launched", []) if x.get("result") == "dispatched"]
        if launched:
            st.success(t("outbound_call_now_started"))
        else:
            info = result.get("not_launched") or (result.get("launched") or [{}])[0]
            reason = info.get("blocked_reason") or info.get("reason") or info.get("status") or result.get("error")
            st.warning(t("outbound_call_now_blocked", reason=_error_label(t, str(reason))))


def _render_history(ctx: AppContext, recipients: list[dict[str, Any]]) -> None:
    t = ctx.t_fn
    client_id = ctx.selected_client_id
    st.markdown(f"**{t('outbound_history_title')}**")
    if st.button(t("outbound_refresh"), key=f"outbound_refresh_{client_id}"):
        st.rerun()
    try:
        calls = fetch_recent_calls(ctx.supabase, client_id)
    except Exception as exc:
        st.error(t("outbound_error", error=exc))
        return
    if not calls:
        st.caption(t("outbound_history_empty"))
        return
    names = {str(r["id"]): r.get("display_name") or "" for r in recipients}
    df = pd.DataFrame(calls)
    tz = ctx.client_tz
    for col in ("created_at", "scheduled_for"):
        df[col] = pd.to_datetime(df[col], utc=True, errors="coerce").dt.tz_convert(tz).dt.strftime("%Y-%m-%d %H:%M")
    df["contact"] = df["recipient_id"].map(lambda v: names.get(str(v), ""))
    df["status"] = df["status"].map(lambda s: t(f"outbound_status_{s}"))
    df["blocked_reason"] = df["blocked_reason"].fillna("").map(lambda r: _error_label(t, r) if r else "")
    st.dataframe(
        df[["created_at", "scheduled_for", "contact", "status", "outcome", "blocked_reason",
            "trigger", "attempt", "duration_seconds"]],
        hide_index=True,
        use_container_width=True,
    )
