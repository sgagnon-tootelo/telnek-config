"""Page « 🧪 Appels test » (AME-29) — administrateurs seulement.

Deux sélecteurs indépendants : le CLIENT (tout client ayant un numéro Amélie) et
le TYPE de test (prise de message, heures d'ouverture, adresse…). Éditeur des
types de test, bouton « Lancer un appel test » (vrai appel, via l'Edge Function
test-call-dispatch), statut des demandes et rapport de chaque appel.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from app_context import AppContext
from test_calls_store import (
    CHECK_KEYS,
    DEFAULT_DURATION_S,
    DEFAULT_PERSONA_NAME,
    DEFAULT_PERSONA_PHONE,
    MAX_DURATION_S,
    MIN_DURATION_S,
    VOICES,
    check_mark,
    client_label,
    fetch_requests,
    fetch_scenarios,
    fetch_test_clients,
    has_active_request,
    queue_test_call_request,
    reap_stuck,
    report_check_rows,
    save_scenario,
    trigger_test_dispatch,
    type_available_for_client,
)

NEW = "__new__"


def _err(t, code: str) -> str:
    key = f"tests_err_{code}"
    label = t(key)
    return code if label == key else label


def render_test_calls_page(ctx: AppContext) -> None:
    t = ctx.t_fn
    st.subheader(t("tests_title"))
    if not ctx.is_admin:
        st.warning(t("tests_admin_only"))
        return
    try:
        reap_stuck(ctx.supabase)
        clients = fetch_test_clients(ctx.supabase)
        scenarios = fetch_scenarios(ctx.supabase)
    except Exception:
        # Tables pas encore créées (migration non appliquée).
        st.info(t("tests_not_ready"))
        return
    st.caption(t("tests_intro"))
    if not clients:
        st.info(t("tests_no_clients"))
        return

    # --- Sélecteurs indépendants : client + type de test ---
    by_client = {str(c["id"]): c for c in clients}
    ids = list(by_client)
    if st.session_state.get("ame29_client_sel") not in ids:
        st.session_state["ame29_client_sel"] = (
            ctx.selected_client_id if ctx.selected_client_id in ids else ids[0]
        )
    col1, col2 = st.columns(2)
    with col1:
        client_id = st.selectbox(
            t("tests_client_pick"),
            options=ids,
            format_func=lambda v: client_label(by_client[v]),
            key="ame29_client_sel",
        )
    client = by_client[client_id]
    active_types = [s for s in scenarios if s.get("active")]
    available = [s for s in active_types if type_available_for_client(s, client)]
    hidden = [s for s in active_types if s not in available]
    by_type = {str(s["id"]): s for s in available}
    with col2:
        type_id = (
            st.selectbox(
                t("tests_type_pick"),
                options=list(by_type),
                format_func=lambda v: by_type[v]["name"],
                key=f"tests_type_{client_id}",
            )
            if by_type
            else None
        )
    if hidden:
        st.caption(t("tests_types_hidden", types=", ".join(s["name"] for s in hidden)))
    try:
        requests = fetch_requests(ctx.supabase, client_id)
    except Exception:
        st.info(t("tests_not_ready"))
        return

    st.divider()
    _render_launch(
        ctx, client, by_type.get(str(type_id)) if type_id else None, requests
    )
    st.divider()
    _render_requests(ctx, client_id, scenarios, requests)
    st.divider()
    _render_type_editor(ctx, scenarios)


def _render_type_editor(ctx: AppContext, scenarios: list[dict[str, Any]]) -> None:
    t = ctx.t_fn
    with st.expander(t("tests_types_title")):
        by_id = {str(s["id"]): s for s in scenarios}
        options = [*by_id.keys(), NEW]
        choice = st.selectbox(
            t("tests_type_edit_pick"),
            options=options,
            format_func=lambda v: (
                t("tests_type_new")
                if v == NEW
                else f"{by_id[v]['name']}{'' if by_id[v].get('active') else ' ' + t('tests_inactive')}"
            ),
            key="tests_type_edit_pick",
        )
        sc = by_id.get(choice, {})
        with st.form(f"tests_type_form_{choice}"):
            name = st.text_input(t("tests_name"), value=sc.get("name", ""))
            goal = st.text_area(
                t("tests_goal"), value=sc.get("goal", ""), help=t("tests_goal_help")
            )
            persona = st.text_area(t("tests_persona"), value=sc.get("persona", ""))
            col1, col2, col3 = st.columns(3)
            with col1:
                persona_name = st.text_input(
                    t("tests_persona_name"),
                    value=sc.get("persona_name", DEFAULT_PERSONA_NAME),
                    help=t("tests_persona_name_help"),
                )
                persona_phone = st.text_input(
                    t("tests_persona_phone"),
                    value=sc.get("persona_phone", DEFAULT_PERSONA_PHONE),
                )
            with col2:
                voice = st.selectbox(
                    t("tests_voice"),
                    options=VOICES,
                    index=VOICES.index(sc.get("voice", "rex"))
                    if sc.get("voice", "rex") in VOICES
                    else 0,
                )
                requires_calendar = st.toggle(
                    t("tests_requires_calendar"),
                    value=bool(sc.get("requires_calendar", False)),
                    help=t("tests_requires_calendar_help"),
                )
            with col3:
                duration = st.number_input(
                    t("tests_max_duration"),
                    min_value=MIN_DURATION_S,
                    max_value=MAX_DURATION_S,
                    value=int(sc.get("max_duration_s") or DEFAULT_DURATION_S),
                    step=30,
                )
                active = st.toggle(
                    t("tests_active"), value=bool(sc.get("active", True))
                )
            checks = st.multiselect(
                t("tests_checks"),
                options=CHECK_KEYS,
                default=[
                    k
                    for k in (sc.get("expected_checks") or ["greeting", "no_transfer"])
                    if k in CHECK_KEYS
                ],
                format_func=lambda k: t(f"tests_check_{k}"),
            )
            if st.form_submit_button(t("tests_save"), type="primary"):
                try:
                    save_scenario(
                        ctx.supabase,
                        {
                            "name": name,
                            "goal": goal,
                            "persona": persona,
                            "persona_name": persona_name,
                            "persona_phone": persona_phone,
                            "voice": voice,
                            "max_duration_s": duration,
                            "active": active,
                            "requires_calendar": requires_calendar,
                            "expected_checks": checks,
                        },
                        None if choice == NEW else choice,
                        st.session_state.get("user_email"),
                    )
                except ValueError as exc:
                    st.error(_err(t, str(exc)))
                    return
                except Exception as exc:
                    st.error(t("tests_error", error=exc))
                    return
                st.success(t("tests_saved"))
                st.rerun()


def _render_launch(
    ctx: AppContext,
    client: dict[str, Any],
    scenario: dict[str, Any] | None,
    requests: list[dict[str, Any]],
) -> None:
    t = ctx.t_fn
    client_id = str(client["id"])
    st.markdown(f"**{t('tests_launch_title')}**")
    st.caption(t("tests_launch_caption"))
    if scenario is None:
        st.info(t("tests_launch_empty"))
        return
    st.markdown(
        t(
            "tests_launch_summary",
            client=client_label(client),
            type=scenario["name"],
            number=client.get("callee_number") or "—",
        )
    )
    if scenario.get("requires_calendar"):
        st.warning(t("tests_launch_calendar_warning"))
    busy = has_active_request(requests)
    if busy:
        st.info(t("tests_launch_busy"))
    confirm = st.checkbox(
        t("tests_launch_confirm"), key=f"tests_launch_ok_{client_id}_{scenario['id']}"
    )
    if not st.button(
        t("tests_launch_button"),
        type="primary",
        disabled=busy or not confirm,
        key=f"tests_launch_btn_{client_id}",
    ):
        return
    try:
        request_id = queue_test_call_request(
            ctx.supabase, scenario, client, st.session_state.get("user_email")
        )
    except ValueError as exc:
        st.error(_err(t, str(exc)))
        return
    except Exception as exc:
        st.error(t("tests_error", error=exc))
        return
    token = st.secrets.get("TEST_CALL_DISPATCH_TOKEN")
    if not token:
        st.warning(t("tests_launch_no_token"))
        return
    try:
        result = trigger_test_dispatch(st.secrets["SUPABASE_URL"], token, request_id)
    except Exception as exc:
        st.warning(t("tests_launch_dispatch_err", error=exc))
        return
    if result.get("ok"):
        st.success(t("tests_launch_started"))
    else:
        st.warning(t("tests_launch_failed", reason=_err(t, str(result.get("error")))))


def _render_requests(
    ctx: AppContext,
    client_id: str,
    scenarios: list[dict[str, Any]],
    requests: list[dict[str, Any]],
) -> None:
    t = ctx.t_fn
    st.markdown(f"**{t('tests_history_title', client=client_id)}**")
    if st.button(t("tests_refresh"), key=f"tests_refresh_{client_id}"):
        st.rerun()
    if not requests:
        st.caption(t("tests_history_empty"))
        return
    names = {str(s["id"]): s.get("name", "") for s in scenarios}
    tz = ctx.client_tz
    df = pd.DataFrame(requests)
    df["requested_at"] = (
        pd.to_datetime(df["requested_at"], utc=True, errors="coerce")
        .dt.tz_convert(tz)
        .dt.strftime("%Y-%m-%d %H:%M")
    )
    df["scenario"] = df["scenario_id"].map(lambda v: names.get(str(v), ""))
    df["result"] = df["report"].map(
        lambda r: "" if not isinstance(r, dict) else check_mark(bool(r.get("passed")))
    )
    df["status_label"] = df["status"].map(lambda s: t(f"tests_status_{s}"))
    st.dataframe(
        df[["requested_at", "scenario", "status_label", "result", "error"]].rename(
            columns={
                "requested_at": t("tests_col_when"),
                "scenario": t("tests_col_type"),
                "status_label": t("tests_col_status"),
                "result": t("tests_col_result"),
                "error": t("tests_col_error"),
            }
        ),
        use_container_width=True,
        hide_index=True,
    )
    by_id = {str(r["id"]): r for r in requests}
    pick = st.selectbox(
        t("tests_report_pick"),
        options=list(by_id),
        format_func=lambda v: (
            f"{df.loc[df['id'] == v, 'requested_at'].iloc[0]} — "
            f"{names.get(str(by_id[v].get('scenario_id')), '')}"
        ),
        key=f"tests_report_pick_{client_id}",
    )
    _render_report(t, by_id[pick])


def _render_report(t, req: dict[str, Any]) -> None:
    report = req.get("report") if isinstance(req.get("report"), dict) else None
    if not report:
        st.caption(t("tests_report_none"))
        if req.get("error"):
            st.error(_err(t, str(req["error"])))
        return
    if report.get("passed"):
        st.success(t("tests_report_passed"))
    else:
        st.warning(t("tests_report_failed"))
    for key, ok in report_check_rows(report):
        st.markdown(f"{check_mark(ok)} {t(f'tests_check_{key}')}")
    col1, col2, col3 = st.columns(3)
    notes = report.get("notifications") or {}
    col1.metric(
        t("tests_report_duration"), f"{report.get('duration_seconds') or '—'} s"
    )
    col2.metric(
        t("tests_report_sms"),
        notes.get("sms_count") if notes.get("sms_count") is not None else "—",
    )
    col3.metric(
        t("tests_report_email"),
        notes.get("email_count") if notes.get("email_count") is not None else "—",
    )
    msg = report.get("message") or {}
    if any(msg.values()):
        st.caption(
            t(
                "tests_report_message",
                name=msg.get("name") or "—",
                number=msg.get("number") or "—",
                reason=msg.get("reason") or "—",
            )
        )
    for issue in report.get("issues") or []:
        st.markdown(f"• {issue}")
    if report.get("transcript_excerpt"):
        with st.expander(t("tests_report_transcript")):
            st.text(report["transcript_excerpt"])
