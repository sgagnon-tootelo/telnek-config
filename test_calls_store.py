"""Données de la page « Appels test » (AME-29) : types de test génériques (sans
client), clients joignables et demandes d'appel test (client + type choisis
séparément).

Réservé aux administrateurs (RLS is_admin() côté Supabase). Le lancement réel passe
par l'Edge Function test-call-dispatch (secret TEST_CALL_DISPATCH_TOKEN) ; aucun
secret LiveKit ni SIP n'est ici.
"""

from __future__ import annotations

import json
import re
from typing import Any

VOICES = ["rex", "sal", "leo", "ara", "eve"]
CHECK_KEYS = [
    "greeting",
    "message_taken",
    "caller_name",
    "callback_number",
    "sms_sent",
    "email_sent",
    "hours_match",
    "address_match",
    "appointment_booked",
    "no_transfer",
]
REQUEST_STATUSES = ["queued", "dialing", "in_progress", "done", "failed"]
ACTIVE_STATUSES = {"queued", "dialing", "in_progress"}
MIN_DURATION_S, MAX_DURATION_S, DEFAULT_DURATION_S = 30, 600, 180
DEFAULT_PERSONA_NAME = "Test Rex"
DEFAULT_PERSONA_PHONE = "+15149474976"
E164_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")


def normalize_e164(value: Any) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if not digits:
        return ""
    if len(digits) == 10:
        digits = "1" + digits
    return "+" + digits


def normalize_checks(value: Any) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = [v.strip() for v in value.split(",")]
    if not isinstance(value, (list, tuple)):
        return list(CHECK_KEYS)
    out = [str(v) for v in value if str(v) in CHECK_KEYS]
    return list(dict.fromkeys(out)) or list(CHECK_KEYS)


def validate_scenario(data: dict[str, Any]) -> dict[str, Any]:
    """Nettoie et valide un scénario avant écriture. Lève ValueError(code)."""
    name = str(data.get("name") or "").strip()
    if not name:
        raise ValueError("name_required")
    goal = str(data.get("goal") or "").strip()
    if not goal:
        raise ValueError("goal_required")
    persona_name = re.sub(r"\s+", " ", str(data.get("persona_name") or "")).strip()
    persona_name = persona_name or DEFAULT_PERSONA_NAME
    if "test" not in persona_name.lower():
        raise ValueError("persona_not_test")
    phone = normalize_e164(data.get("persona_phone")) or DEFAULT_PERSONA_PHONE
    if not E164_RE.match(phone):
        raise ValueError("bad_phone")
    voice = str(data.get("voice") or "rex").lower()
    if voice not in VOICES:
        raise ValueError("bad_voice")
    try:
        duration = int(data.get("max_duration_s") or DEFAULT_DURATION_S)
    except (TypeError, ValueError):
        raise ValueError("bad_duration") from None
    if not MIN_DURATION_S <= duration <= MAX_DURATION_S:
        raise ValueError("bad_duration")
    return {
        "name": name,
        "requires_calendar": bool(data.get("requires_calendar", False)),
        "persona_name": persona_name,
        "persona_phone": phone,
        "goal": goal,
        "persona": str(data.get("persona") or "").strip(),
        "expected_checks": normalize_checks(data.get("expected_checks")),
        "voice": voice,
        "max_duration_s": duration,
        "active": bool(data.get("active", True)),
    }


def fetch_scenarios(supabase: Any) -> list[dict[str, Any]]:
    """Tous les types de test (génériques, sans client)."""
    resp = (
        supabase.table("test_scenarios")
        .select("*")
        .order("sort_order")
        .order("name")
        .execute()
    )
    return resp.data or []


CLIENT_COLUMNS = (
    "id, company_name, callee_number, active, google_refresh_token, agent_name"
)


def fetch_test_clients(supabase: Any) -> list[dict[str, Any]]:
    """Clients actifs qui ont un numéro Amélie (clients.callee_number)."""
    resp = supabase.table("clients").select(CLIENT_COLUMNS).eq("active", True).execute()
    rows = [c for c in (resp.data or []) if str(c.get("callee_number") or "").strip()]
    return sorted(rows, key=lambda c: str(c.get("id") or "").lower())


def client_supports_calendar(client: dict[str, Any] | None) -> bool:
    return bool(client) and bool(str(client.get("google_refresh_token") or "").strip())


def type_available_for_client(scenario: dict[str, Any], client: dict[str, Any]) -> bool:
    """Un type « agenda requis » n'est offert que si le client a un agenda Google."""
    return not scenario.get("requires_calendar") or client_supports_calendar(client)


def client_label(client: dict[str, Any]) -> str:
    name = client.get("company_name") or ""
    return f"{client.get('id')} — {name}" if name else str(client.get("id"))


def save_scenario(
    supabase: Any, data: dict[str, Any], scenario_id: str | None, created_by: str | None
) -> str:
    row = validate_scenario(data)
    if scenario_id:
        supabase.table("test_scenarios").update(row).eq("id", scenario_id).execute()
        return scenario_id
    row["created_by"] = created_by
    resp = supabase.table("test_scenarios").insert(row).execute()
    return str((resp.data or [{}])[0].get("id"))


def has_active_request(requests: list[dict[str, Any]]) -> bool:
    return any(r.get("status") in ACTIVE_STATUSES for r in requests)


def queue_test_call_request(
    supabase: Any,
    scenario: dict[str, Any],
    client: dict[str, Any],
    requested_by: str | None,
) -> str:
    """Demande « queued » pour le client ET le type choisis (indépendants)."""
    if not scenario.get("active"):
        raise ValueError("scenario_inactive")
    if not str(client.get("callee_number") or "").strip():
        raise ValueError("client_without_amelie_number")
    if not type_available_for_client(scenario, client):
        raise ValueError("calendar_required")
    resp = (
        supabase.table("test_call_requests")
        .insert(
            {
                "scenario_id": scenario["id"],
                "client_id": client["id"],
                "status": "queued",
                "requested_by": requested_by,
            }
        )
        .execute()
    )
    return str((resp.data or [{}])[0].get("id"))


def fetch_requests(
    supabase: Any, client_id: str, limit: int = 20
) -> list[dict[str, Any]]:
    resp = (
        supabase.table("test_call_requests")
        .select(
            "id, scenario_id, client_id, status, requested_by, requested_at, dialing_at, "
            "answered_at, ended_at, livekit_room_name, inbound_room_name, appel_id, "
            "report, report_text, error"
        )
        .eq("client_id", client_id)
        .order("requested_at", desc=True)
        .limit(limit)
        .execute()
    )
    return resp.data or []


def reap_stuck(supabase: Any) -> None:
    """Passe en « failed » les demandes bloquées depuis 15 min (best effort)."""
    try:
        supabase.rpc("test_call_reap_stuck").execute()
    except Exception:
        pass


def report_check_rows(report: dict[str, Any] | None) -> list[tuple[str, bool | None]]:
    """[(clé, résultat)] dans l'ordre de CHECK_KEYS, pour l'affichage."""
    checks = (report or {}).get("checks") or {}
    ordered = [k for k in CHECK_KEYS if k in checks]
    ordered += [k for k in checks if k not in CHECK_KEYS]
    return [(k, checks[k]) for k in ordered]


def check_mark(value: bool | None) -> str:
    return "✅" if value is True else ("❌" if value is False else "❔")


def trigger_test_dispatch(
    supabase_url: str, token: str, request_id: str, timeout: float = 25.0
) -> dict[str, Any]:
    """Appelle l'Edge Function test-call-dispatch pour lancer CETTE demande."""
    import httpx

    url = supabase_url.rstrip("/") + "/functions/v1/test-call-dispatch"
    resp = httpx.post(
        url,
        json={"request_id": request_id},
        headers={"x-test-call-token": token, "Content-Type": "application/json"},
        timeout=timeout,
    )
    try:
        data = resp.json()
    except ValueError:
        data = {"ok": False, "error": f"http_{resp.status_code}"}
    data.setdefault("http_status", resp.status_code)
    return data
