"""Pure helpers for the global dashboard: period, live rows, and call totals."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

MONTREAL = ZoneInfo("America/Montreal")

_MONTHS = {
    "fr": (
        "janvier",
        "février",
        "mars",
        "avril",
        "mai",
        "juin",
        "juillet",
        "août",
        "septembre",
        "octobre",
        "novembre",
        "décembre",
    ),
    "en": (
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ),
}


def period_start(period: str, now: datetime) -> datetime | None:
    """UTC instant where the selected dashboard period begins. None means all time."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if period == "all":
        return None
    if period == "today":
        local = now.astimezone(MONTREAL)
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        return start.astimezone(timezone.utc)
    if period == "7d":
        return now - timedelta(days=7)
    raise ValueError(f"unknown period: {period}")


def format_call_moment(moment: datetime, lang: str) -> str:
    """Local Montreal timestamp with an explicit month name."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(MONTREAL)
    months = _MONTHS["en"] if lang.startswith("en") else _MONTHS["fr"]
    month = months[local.month - 1]
    clock = local.strftime("%H:%M:%S")
    if lang.startswith("en"):
        return f"{month} {local.day}, {local.year} at {clock}"
    return f"{local.day} {month} {local.year} à {clock}"


def live_duration(started_at: datetime, now: datetime) -> tuple[str, bool]:
    """Return a short label and whether the call has already passed one minute.

    The long flag is independent of the label text, so a French phrase that
    contains "min" does not mark a short call as long.
    """
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    seconds = max((now - started_at).total_seconds(), 0)
    if seconds <= 60:
        return "short", False
    return str(int(seconds // 60)), True


def _flag(df: pd.DataFrame, column: str) -> pd.Series:
    if column not in df.columns:
        return pd.Series(False, index=df.index)
    return df[column].fillna(False).astype(bool)


def _duration(df: pd.DataFrame) -> pd.Series:
    if "duration_seconds" not in df.columns:
        return pd.Series(dtype="float64")
    return pd.to_numeric(df["duration_seconds"], errors="coerce")


def _average_seconds(duration: pd.Series) -> float:
    valid = duration.dropna()
    if valid.empty:
        return 0.0
    return round(float(valid.mean()), 1)


def summarize_calls(df: pd.DataFrame, *, unknown_label: str = "Inconnu") -> dict:
    """Totals plus one row per client. Duration is the mean of calls, not of clients."""
    empty = {
        "total": 0,
        "completed": 0,
        "abandoned": 0,
        "booked": 0,
        "confirmed": 0,
        "cancelled": 0,
        "avg_duration_s": 0.0,
        "transferred": 0,
        "transferred_success": 0,
        "messages": 0,
        "clients": pd.DataFrame(),
    }
    if df is None or df.empty:
        return empty

    work = df.copy()
    names = work.get("company_name")
    if names is None:
        work["company_name"] = unknown_label
    else:
        work["company_name"] = names.fillna(unknown_label).replace("", unknown_label)
    if "client_id" not in work.columns:
        work["client_id"] = work["company_name"]
    status = work["status"] if "status" in work.columns else pd.Series("", index=work.index)
    work["_completed"] = status.eq("completed")
    work["_abandoned"] = status.eq("abandoned")
    work["_booked"] = _flag(work, "appointment_booked")
    work["_confirmed"] = _flag(work, "appointment_confirmed")
    work["_cancelled"] = _flag(work, "appointment_cancelled")
    work["_transferred"] = _flag(work, "transfer_attempted")
    work["_transferred_ok"] = _flag(work, "transfer_success")
    work["_messages"] = _flag(work, "message_taken")
    work["_duration"] = _duration(work)

    def _row(group: pd.DataFrame) -> dict:
        return {
            "client_id": group["client_id"].iloc[0],
            "company_name": group["company_name"].iloc[0],
            "total": int(len(group)),
            "completed": int(group["_completed"].sum()),
            "abandoned": int(group["_abandoned"].sum()),
            "booked": int(group["_booked"].sum()),
            "transferred": int(group["_transferred"].sum()),
            "messages": int(group["_messages"].sum()),
            "avg_duration_s": _average_seconds(group["_duration"]),
        }

    clients = pd.DataFrame([_row(group) for _, group in work.groupby("client_id", sort=False)])
    clients = clients.sort_values(["total", "company_name"], ascending=[False, True])
    return {
        "total": int(len(work)),
        "completed": int(work["_completed"].sum()),
        "abandoned": int(work["_abandoned"].sum()),
        "booked": int(work["_booked"].sum()),
        "confirmed": int(work["_confirmed"].sum()),
        "cancelled": int(work["_cancelled"].sum()),
        "avg_duration_s": _average_seconds(work["_duration"]),
        "transferred": int(work["_transferred"].sum()),
        "transferred_success": int(work["_transferred_ok"].sum()),
        "messages": int(work["_messages"].sum()),
        "clients": clients.reset_index(drop=True),
    }


LIVE_OUTBOUND_STATUSES = ("dispatching", "dialing", "answered")
LIVE_WINDOW = timedelta(minutes=90)
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def parse_timestamp(value) -> datetime | None:
    """ISO string (or datetime) -> aware UTC datetime. None if missing or invalid."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def outbound_live_start(row: dict) -> datetime | None:
    """Best start instant of an outbound call: started, answered, dispatched, created."""
    for key in ("started_at", "answered_at", "dispatched_at", "created_at"):
        moment = parse_timestamp(row.get(key))
        if moment is not None:
            return moment
    return None


def _phone_key(value) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    # North-American numbers: compare the last 10 digits (514 947-4976 == +15149474976).
    return digits[-10:] if len(digits) >= 10 else digits


def _local_date_time(moment: datetime) -> tuple[str, str]:
    local = moment.astimezone(MONTREAL)
    return local.strftime("%Y-%m-%d"), local.strftime("%H:%M")


def merge_live_calls(
    view_rows: list[dict] | None,
    outbound_rows: list[dict] | None,
    client_names: dict | None = None,
    *,
    now: datetime | None = None,
    window: timedelta = LIVE_WINDOW,
) -> list[dict]:
    """Live calls for the dashboard: vw_appels_clients rows + active outbound_calls.

    view_rows are the in_progress rows already filtered by the query; they
    keep their own direction when present, otherwise inbound.
    outbound_rows from public.outbound_calls are kept only when their
    status is live (dispatching, dialing, answered) and their start is within
    window. An outbound row is dropped when its appel_id already appears
    in the view rows, or when the view already shows the same
    (client_id, number). Result is sorted newest first by start timestamp.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now - window
    names = {str(k): v for k, v in (client_names or {}).items()}

    merged: list[dict] = []
    view_ids: set[str] = set()
    view_numbers: set[tuple[str, str]] = set()
    for row in view_rows or []:
        item = dict(row)
        direction = str(item.get("direction") or "inbound")
        item["direction"] = direction if direction in ("inbound", "outbound") else "inbound"
        item["_start"] = parse_timestamp(item.get("started_at"))
        merged.append(item)
        if item.get("id") is not None:
            view_ids.add(str(item["id"]))
        number = _phone_key(item.get("caller_number"))
        if number:
            view_numbers.add((str(item.get("client_id") or ""), number))

    seen_outbound: set[str] = set()
    for row in outbound_rows or []:
        if not isinstance(row, dict):
            continue
        if row.get("status") not in LIVE_OUTBOUND_STATUSES:
            continue
        start = outbound_live_start(row)
        if start is None or start < cutoff:
            continue
        appel_id = row.get("appel_id")
        if appel_id is not None and str(appel_id) in view_ids:
            continue
        client_id = str(row.get("client_id") or "")
        number = _phone_key(row.get("to_number"))
        if number and (client_id, number) in view_numbers:
            continue
        key = str(row.get("id") or "") or f"{client_id}|{number}|{start.isoformat()}"
        if key in seen_outbound:
            continue
        seen_outbound.add(key)
        call_date, call_time = _local_date_time(start)
        merged.append(
            {
                "id": appel_id or row.get("id"),
                "client_id": row.get("client_id"),
                "company_name": names.get(client_id) or client_id or None,
                "call_date": call_date,
                "call_time": call_time,
                "caller_number": row.get("to_number"),
                "started_at": start.isoformat(),
                "direction": "outbound",
                "_start": start,
            }
        )

    merged.sort(key=lambda item: item.get("_start") or _EPOCH, reverse=True)
    for item in merged:
        item.pop("_start", None)
    return merged


def direction_label(direction, t_fn) -> str:
    """Localized Entrant/Sortant (Inbound/Outbound) label."""
    key = "direction_outbound" if direction == "outbound" else "direction_inbound"
    return t_fn(key)


DIRECTION_FILTERS = ("all", "inbound", "outbound")

_STATUS_LABEL_KEYS = {
    "completed": "filter_status_completed",
    "abandoned": "filter_status_abandoned",
    "transferred": "filter_status_transferred",
    "in_progress": "filter_status_in_progress",
    "voicemail": "filter_status_voicemail",
    "missed": "status_label_missed",
}


def normalize_direction(value) -> str:
    """inbound / outbound; legacy NULL, empty or unknown values count as inbound."""
    if value is None:
        return "inbound"
    try:
        if pd.isna(value):
            return "inbound"
    except (TypeError, ValueError):
        pass
    text = str(value).strip().lower()
    return "outbound" if text == "outbound" else "inbound"


def normalize_direction_filter(direction) -> str:
    """Filter value: all | inbound | outbound (anything else -> all)."""
    text = str(direction or "all").strip().lower()
    return text if text in DIRECTION_FILTERS else "all"


def matches_direction(value, direction) -> bool:
    """True when a call with direction `value` belongs to the filter."""
    wanted = normalize_direction_filter(direction)
    return wanted == "all" or normalize_direction(value) == wanted


def filter_calls_by_direction(rows: list[dict] | None, direction) -> list[dict]:
    """Keep rows matching all / inbound / outbound (NULL direction = inbound)."""
    return [row for row in rows or [] if matches_direction(row.get("direction"), direction)]


def direction_query_filter(direction) -> tuple[str, str] | None:
    """Server-side filter for public.appels: (method, expression) or None for all.

    inbound -> or_("direction.eq.inbound,direction.is.null")  (legacy NULL = inbound)
    outbound -> eq_("direction", "outbound")
    """
    wanted = normalize_direction_filter(direction)
    if wanted == "inbound":
        return ("or_", "direction.eq.inbound,direction.is.null")
    if wanted == "outbound":
        return ("eq", "outbound")
    return None


def attach_company_names(rows: list[dict] | None, client_names: dict | None) -> list[dict]:
    """Copy rows from public.appels with company_name from public.clients.

    Falls back to client_id (as text) when the client has no known name.
    """
    names = {str(k): v for k, v in (client_names or {}).items() if v}
    out: list[dict] = []
    for row in rows or []:
        item = dict(row)
        client_id = item.get("client_id")
        key = str(client_id) if client_id is not None else ""
        item["company_name"] = names.get(key) or item.get("company_name") or (key or None)
        item["direction"] = normalize_direction(item.get("direction"))
        out.append(item)
    return out


def status_label(status, t_fn) -> str:
    """Localized status label, same mapping as vw_appels_clients.status_label.

    completed/abandoned/transferred/voicemail/in_progress reuse the history
    filter labels; outbound calls that were not answered are 'missed'.
    Unknown statuses are shown as-is (like the view), missing status -> em dash.
    """
    if status is None:
        return "\u2014"
    try:
        if pd.isna(status):
            return "\u2014"
    except (TypeError, ValueError):
        pass
    text = str(status).strip()
    if not text:
        return "\u2014"
    key = _STATUS_LABEL_KEYS.get(text.lower())
    return t_fn(key) if key else text


def select_last_call(rows: list[dict] | None, direction="all") -> dict | None:
    """Most recent call (by started_at) matching the direction filter."""
    candidates = [
        row
        for row in filter_calls_by_direction(rows, direction)
        if parse_timestamp(row.get("started_at")) is not None
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: parse_timestamp(row.get("started_at")))


def last_call_heading_keys(direction) -> tuple[str, str]:
    """(subheader key, metric label key) for the last-call block.

    'all' says 'Dernier appel' (not 'reçu'), since it may be an outbound call.
    """
    wanted = normalize_direction_filter(direction)
    return (f"last_call_global_{wanted}", f"last_call_metric_{wanted}")
