"""Appels sortants automatisés (AME-10) : contacts, campagne, file d'appels.

Fonctions pures (validation, import CSV) + accès Supabase. L'app utilise la clé
service : chaque requête filtre explicitement par client_id (comme
client_contacts_store) ; la RLS protège aussi les accès authentifiés.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from typing import Any

CHANNELS = ("call", "sms", "email")
ACTIVE_CHANNELS = ("call",)  # SMS / courriel : plus tard
CALL_TYPES = ("courtesy", "appointment_confirmation")
ACTIVE_CALL_TYPES = ("courtesy",)
CONSENT_TYPES = ("none", "express", "existing_relationship")
LANGUAGES = ("fr-CA", "en-US")
RECURRENCE_OPTIONS = {"once": None, "weekly": 7, "monthly": 30}

_E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def normalize_phone_e164(raw: Any, default_country_code: str = "1") -> str:
    """« 514 555-0123 » -> « +15145550123 ». ValueError si invalide."""
    text = "" if raw is None else str(raw).strip()
    if not text or text.lower() in ("nan", "none"):
        raise ValueError("phone_required")
    has_plus = text.startswith("+")
    digits = re.sub(r"\D", "", text)
    if has_plus:
        candidate = "+" + digits
    elif len(digits) == 10 and default_country_code == "1":
        candidate = "+1" + digits
    elif len(digits) == 11 and digits.startswith("1"):
        candidate = "+" + digits
    else:
        candidate = "+" + digits
    if not _E164.match(candidate):
        raise ValueError("phone_invalid")
    if candidate.startswith("+1") and len(candidate) != 12:
        raise ValueError("phone_invalid")
    return candidate


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in ("none", "nan") else text


def _clean_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "oui", "o", "y", "x"):
        return True
    if text in ("false", "0", "no", "non", "n", ""):
        return False
    return default


def _norm_header(name: str) -> str:
    text = unicodedata.normalize("NFKD", str(name))
    text = "".join(c for c in text if not unicodedata.combining(c)).strip().lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


CSV_HEADER_ALIASES = {
    "display_name": {"name", "nom", "display_name", "client", "contact", "nom_complet"},
    "phone_e164": {"phone", "telephone", "tel", "phone_e164", "numero", "cellulaire", "mobile"},
    "email": {"email", "courriel", "e_mail", "mail"},
    "language": {"language", "langue", "lang"},
    "consent": {"consent", "consentement"},
    "consent_source": {"consent_source", "source_consentement", "source"},
    "notes": {"notes", "note", "commentaire", "commentaires"},
}


def normalize_language(value: Any) -> str:
    text = _clean_str(value).lower().replace("_", "-")
    return "en-US" if text in ("en", "en-us", "anglais", "english") else "fr-CA"


def normalize_consent(value: Any) -> str:
    text = _clean_str(value).lower()
    if text in CONSENT_TYPES:
        return text
    if text in ("relation", "client", "relation_d_affaires", "existing"):
        return "existing_relationship"
    return "express" if _clean_bool(text, default=False) else "none"


def normalize_recipient_rows(
    rows: list[dict[str, Any]], *, existing_phones: set[str] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Valide et dédoublonne. Retourne (valides, erreurs[{row, phone, error}]).

    Les lignes sans nom ni téléphone sont ignorées. ``existing_phones`` : numéros
    déjà en base (pour l'import CSV -> « doublon »).
    """
    seen: set[str] = set()
    valid: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    existing = existing_phones or set()
    for index, row in enumerate(rows, start=1):
        name = _clean_str(row.get("display_name"))
        raw_phone = _clean_str(row.get("phone_e164"))
        if not name and not raw_phone:
            continue
        try:
            phone = normalize_phone_e164(raw_phone)
        except ValueError as exc:
            errors.append({"row": index, "phone": raw_phone, "error": str(exc)})
            continue
        if phone in seen:
            errors.append({"row": index, "phone": phone, "error": "duplicate"})
            continue
        if phone in existing:
            errors.append({"row": index, "phone": phone, "error": "already_exists"})
            continue
        seen.add(phone)
        consent = row.get("consent_type")
        if consent is None and "consent" in row:
            consent = row.get("consent")
        channel = _clean_str(row.get("preferred_channel")) or "call"
        valid.append(
            {
                "id": _clean_str(row.get("id")) or None,
                "display_name": name,
                "phone_e164": phone,
                "email": _clean_str(row.get("email")) or None,
                "preferred_channel": channel if channel in CHANNELS else "call",
                "language": normalize_language(row.get("language")),
                "consent_type": normalize_consent(consent),
                "consent_source": _clean_str(row.get("consent_source")) or None,
                "do_not_contact": _clean_bool(row.get("do_not_contact")),
                "active": _clean_bool(row.get("active"), default=True),
                "in_campaign": _clean_bool(row.get("in_campaign"), default=True),
                "notes": _clean_str(row.get("notes")) or None,
            }
        )
    return valid, errors


def parse_recipients_csv(
    content: bytes | str, *, existing_phones: set[str] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """CSV (« , » ou « ; », UTF-8 avec ou sans BOM) -> (valides, erreurs)."""
    text = content.decode("utf-8-sig") if isinstance(content, bytes) else content
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    mapping: dict[str, str] = {}
    for header in reader.fieldnames or []:
        key = _norm_header(header)
        for target, aliases in CSV_HEADER_ALIASES.items():
            if key in aliases and target not in mapping.values():
                mapping[header] = target
                break
    if "phone_e164" not in mapping.values():
        return [], [{"row": 0, "phone": "", "error": "missing_phone_column"}]
    rows = []
    for raw in reader:
        row = {target: raw.get(header) for header, target in mapping.items()}
        row.setdefault("active", True)
        rows.append(row)
    return normalize_recipient_rows(rows, existing_phones=existing_phones)


# ---------------------------------------------------------------------------
# Supabase
# ---------------------------------------------------------------------------
RECIPIENT_FIELDS = (
    "display_name",
    "phone_e164",
    "email",
    "preferred_channel",
    "language",
    "consent_type",
    "consent_source",
    "do_not_contact",
    "active",
    "notes",
)


def fetch_recipients(supabase: Any, client_id: str) -> list[dict[str, Any]]:
    resp = (
        supabase.table("outbound_recipients")
        .select("*")
        .eq("client_id", client_id)
        .order("display_name")
        .execute()
    )
    return resp.data or []


def fetch_campaign(supabase: Any, client_id: str, call_type: str = "courtesy") -> dict[str, Any] | None:
    resp = (
        supabase.table("outbound_campaigns")
        .select("*")
        .eq("client_id", client_id)
        .eq("call_type", call_type)
        .limit(1)
        .execute()
    )
    return (resp.data or [None])[0]


def fetch_campaign_member_ids(supabase: Any, campaign_id: str | None) -> set[str]:
    if not campaign_id:
        return set()
    resp = (
        supabase.table("outbound_campaign_recipients")
        .select("recipient_id")
        .eq("campaign_id", campaign_id)
        .execute()
    )
    return {str(r["recipient_id"]) for r in resp.data or []}


def save_campaign(supabase: Any, client_id: str, values: dict[str, Any]) -> dict[str, Any]:
    payload = {k: v for k, v in values.items() if k not in ("id", "client_id")}
    payload["client_id"] = client_id
    payload.setdefault("call_type", "courtesy")
    if payload["call_type"] not in ACTIVE_CALL_TYPES:
        raise ValueError("call_type_not_available")
    resp = (
        supabase.table("outbound_campaigns")
        .upsert(payload, on_conflict="client_id,call_type")
        .execute()
    )
    return (resp.data or [{}])[0]


def save_recipients(
    supabase: Any,
    client_id: str,
    rows: list[dict[str, Any]],
    *,
    existing_ids: set[str],
    campaign_id: str | None,
) -> int:
    """Enregistre les lignes validées (normalize_recipient_rows). Supprime celles retirées."""
    kept = {r["id"] for r in rows if r.get("id")}
    for rid in existing_ids - kept:
        supabase.table("outbound_recipients").delete().eq("id", rid).eq("client_id", client_id).execute()
    members: list[str] = []
    removed: list[str] = []
    for row in rows:
        payload = {k: row.get(k) for k in RECIPIENT_FIELDS}
        payload["client_id"] = client_id
        if row.get("id"):
            resp = (
                supabase.table("outbound_recipients")
                .update(payload)
                .eq("id", row["id"])
                .eq("client_id", client_id)
                .execute()
            )
        else:
            resp = (
                supabase.table("outbound_recipients")
                .upsert(payload, on_conflict="client_id,phone_e164")
                .execute()
            )
        saved = (resp.data or [{}])[0]
        rid = saved.get("id") or row.get("id")
        if rid:
            (members if row.get("in_campaign", True) else removed).append(str(rid))
    if campaign_id:
        if members:
            supabase.table("outbound_campaign_recipients").upsert(
                [{"campaign_id": campaign_id, "recipient_id": rid} for rid in members],
                on_conflict="campaign_id,recipient_id",
            ).execute()
        for rid in removed:
            supabase.table("outbound_campaign_recipients").delete().eq(
                "campaign_id", campaign_id
            ).eq("recipient_id", rid).execute()
    return len(rows)


def queue_test_call(
    supabase: Any,
    client_id: str,
    recipient: dict[str, Any],
    *,
    requested_by: str | None,
    purpose: str | None,
) -> str:
    if str(recipient.get("client_id")) != str(client_id):
        raise ValueError("recipient_other_client")
    if recipient.get("do_not_contact"):
        raise ValueError("do_not_contact")
    resp = (
        supabase.table("outbound_calls")
        .insert(
            {
                "client_id": client_id,
                "recipient_id": recipient["id"],
                "to_number": recipient["phone_e164"],
                "call_type": "courtesy",
                "purpose": purpose or None,
                "trigger": "manual",
                "requested_by": requested_by,
                "status": "queued",
            }
        )
        .execute()
    )
    return str((resp.data or [{}])[0].get("id"))


def fetch_recent_calls(supabase: Any, client_id: str, limit: int = 25) -> list[dict[str, Any]]:
    resp = (
        supabase.table("outbound_calls")
        .select(
            "id, created_at, scheduled_for, status, outcome, blocked_reason, trigger, "
            "attempt, to_number, duration_seconds, recipient_id, error"
        )
        .eq("client_id", client_id)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return resp.data or []


def trigger_dispatch(supabase_url: str, token: str, call_id: str, timeout: float = 25.0) -> dict[str, Any]:
    """Appelle l'Edge Function outbound-dispatch pour lancer CET appel maintenant."""
    import httpx

    url = supabase_url.rstrip("/") + "/functions/v1/outbound-dispatch"
    resp = httpx.post(
        url,
        json={"call_id": call_id},
        headers={"x-outbound-token": token, "Content-Type": "application/json"},
        timeout=timeout,
    )
    try:
        data = resp.json()
    except ValueError:
        data = {"ok": False, "error": f"http_{resp.status_code}"}
    data.setdefault("http_status", resp.status_code)
    return data
