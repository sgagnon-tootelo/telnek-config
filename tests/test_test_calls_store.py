"""AME-29 : page « Appels test » — types de test génériques, clients, demandes, nav."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import i18n
from test_calls_store import (
    CHECK_KEYS,
    REQUEST_STATUSES,
    check_mark,
    client_label,
    client_supports_calendar,
    fetch_scenarios,
    fetch_test_clients,
    has_active_request,
    normalize_checks,
    queue_test_call_request,
    report_check_rows,
    save_scenario,
    type_available_for_client,
    validate_scenario,
)
from ui.nav import NAV_PAGE_TESTS, nav_page_label, nav_pages_for_role

ROOT = Path(__file__).resolve().parent.parent


class FakeTable:
    def __init__(self, log, name):
        self.log, self.name, self.op, self.payload = log, name, None, None

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def eq(self, *args):
        self.log.append((self.name, "eq", args))
        return self

    def execute(self):
        self.log.append((self.name, self.op, self.payload))
        return SimpleNamespace(data=[{"id": "new-id"}])


class FakeSupabase:
    def __init__(self):
        self.log = []

    def table(self, name):
        return FakeTable(self.log, name)


BASE = {"name": "Prise de message", "goal": "laisser un message"}


def test_validate_scenario_defaults():
    row = validate_scenario(BASE)
    assert row["persona_name"] == "Test Rex"
    assert row["persona_phone"] == "+15149474976"
    assert row["voice"] == "rex"
    assert row["max_duration_s"] == 180
    assert row["expected_checks"] == CHECK_KEYS
    assert "client_id" not in row and "target_number" not in row
    assert row["requires_calendar"] is False
    assert row["active"] is True
    assert {"hours_match", "address_match", "appointment_booked"} <= set(CHECK_KEYS)


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"name": " "}, "name_required"),
        ({"goal": ""}, "goal_required"),
        ({"persona_name": "Jean Tremblay"}, "persona_not_test"),
        ({"voice": "bob"}, "bad_voice"),
        ({"max_duration_s": 5}, "bad_duration"),
        ({"max_duration_s": 900}, "bad_duration"),
        ({"max_duration_s": "abc"}, "bad_duration"),
        ({"persona_phone": "12"}, "bad_phone"),
    ],
)
def test_validate_scenario_rejects(patch, code):
    with pytest.raises(ValueError, match=code):
        validate_scenario({**BASE, **patch})


def test_validate_scenario_normalizes_numbers_and_checks():
    row = validate_scenario(
        {
            **BASE,
            "persona_phone": "514 947-4976",
            "requires_calendar": True,
            "expected_checks": ["hours_match", "x"],
        }
    )
    assert row["persona_phone"] == "+15149474976"
    assert row["requires_calendar"] is True
    assert row["expected_checks"] == ["hours_match"]
    assert normalize_checks("[]") == CHECK_KEYS


def test_save_scenario_insert_and_update():
    sb = FakeSupabase()
    assert save_scenario(sb, BASE, None, "admin@x") == "new-id"
    ins = next(e for e in sb.log if e[1] == "insert")
    assert ins[2]["created_by"] == "admin@x"
    sb = FakeSupabase()
    assert save_scenario(sb, BASE, "sc-1", "admin@x") == "sc-1"
    assert ("test_scenarios", "eq", ("id", "sc-1")) in sb.log
    assert "created_by" not in next(e for e in sb.log if e[1] == "update")[2]


CLIENT = {
    "id": "dentaire",
    "company_name": "Centre Dentaire Régional",
    "callee_number": "+14388130657",
}


def test_queue_request_stores_chosen_client_and_type():
    sb = FakeSupabase()
    rid = queue_test_call_request(
        sb, {"id": "type-hours", "active": True}, CLIENT, "admin@x"
    )
    assert rid == "new-id"
    payload = next(e for e in sb.log if e[1] == "insert")[2]
    assert payload == {
        "scenario_id": "type-hours",
        "client_id": "dentaire",
        "status": "queued",
        "requested_by": "admin@x",
    }
    with pytest.raises(ValueError, match="scenario_inactive"):
        queue_test_call_request(sb, {"id": "s", "active": False}, CLIENT, None)
    with pytest.raises(ValueError, match="client_without_amelie_number"):
        queue_test_call_request(sb, {"id": "s", "active": True}, {"id": "x"}, None)
    with pytest.raises(ValueError, match="calendar_required"):
        queue_test_call_request(
            sb, {"id": "rdv", "active": True, "requires_calendar": True}, CLIENT, None
        )
    # même type, autre client qui a un agenda : accepté
    queue_test_call_request(
        sb,
        {"id": "rdv", "active": True, "requires_calendar": True},
        {
            "id": "telnekdev",
            "callee_number": "+14386055185",
            "google_refresh_token": "t",
        },
        None,
    )


class ListTable:
    def __init__(self, rows, log, name):
        self.rows, self.log, self.name = rows, log, name

    def __getattr__(self, attr):
        def op(*args, **kwargs):
            self.log.append((self.name, attr, args))
            return self

        return op

    def execute(self):
        return SimpleNamespace(data=self.rows)


class ListSupabase:
    def __init__(self, tables):
        self.tables, self.log = tables, []

    def table(self, name):
        return ListTable(self.tables.get(name, []), self.log, name)


def test_fetch_test_clients_keeps_active_clients_with_amelie_number():
    sb = ListSupabase(
        {
            "clients": [
                {"id": "telnekdev", "callee_number": "+14386055185"},
                {"id": "Avocats", "callee_number": "+14388135277"},
                {"id": "sansnumero", "callee_number": ""},
                {"id": "nul", "callee_number": None},
            ]
        }
    )
    ids = [c["id"] for c in fetch_test_clients(sb)]
    assert ids == ["Avocats", "telnekdev"]
    assert ("clients", "eq", ("active", True)) in sb.log


def test_fetch_scenarios_is_not_filtered_by_client():
    sb = ListSupabase({"test_scenarios": [{"id": "a"}, {"id": "b"}]})
    assert len(fetch_scenarios(sb)) == 2
    assert not any(e[1] == "eq" for e in sb.log)


def test_type_availability_and_labels():
    assert client_supports_calendar({"google_refresh_token": "tok"})
    assert not client_supports_calendar({"google_refresh_token": None})
    rdv = {"requires_calendar": True}
    assert not type_available_for_client(rdv, CLIENT)
    assert type_available_for_client(rdv, {"google_refresh_token": "tok"})
    assert type_available_for_client({}, CLIENT)
    assert client_label(CLIENT) == "dentaire — Centre Dentaire Régional"
    assert client_label({"id": "x"}) == "x"


def test_has_active_request():
    assert has_active_request([{"status": "dialing"}])
    assert not has_active_request([{"status": "done"}, {"status": "failed"}])


def test_report_rows_and_marks():
    rows = report_check_rows(
        {"checks": {"sms_sent": False, "greeting": True, "zz": None}}
    )
    assert rows == [("greeting", True), ("sms_sent", False), ("zz", None)]
    assert [check_mark(v) for v in (True, False, None)] == ["✅", "❌", "❔"]
    assert report_check_rows(None) == []


def test_tests_page_is_admin_only():
    assert NAV_PAGE_TESTS in nav_pages_for_role(True)
    assert NAV_PAGE_TESTS not in nav_pages_for_role(False)
    assert nav_page_label(NAV_PAGE_TESTS, lambda k: k) == "tab_tests"


def test_all_tests_keys_translated_fr_and_en():
    src = (ROOT / "views" / "test_calls.py").read_text(encoding="utf-8")
    keys = set(re.findall(r't\(\s*"(tests_[a-z_]+)"', src))
    keys |= {f"tests_check_{k}" for k in CHECK_KEYS}
    keys |= {f"tests_status_{s}" for s in REQUEST_STATUSES}
    keys.add("tab_tests")
    for lang in ("fr", "en"):
        missing = sorted(k for k in keys if k not in i18n.TRANSLATIONS[lang])
        assert missing == [], (lang, missing)
    fr = {k for k in i18n.TRANSLATIONS["fr"] if k.startswith("tests_")}
    en = {k for k in i18n.TRANSLATIONS["en"] if k.startswith("tests_")}
    assert fr == en


def test_view_never_reads_livekit_or_sip_secrets():
    src = (ROOT / "views" / "test_calls.py").read_text(encoding="utf-8")
    src += (ROOT / "test_calls_store.py").read_text(encoding="utf-8")
    for secret in ("LIVEKIT_API_SECRET", "TELNEK_TEST_SIP_PASSWORD", "SIP_PASSWORD"):
        assert secret not in src
