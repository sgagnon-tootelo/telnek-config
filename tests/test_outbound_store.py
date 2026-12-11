from pathlib import Path

import pytest

from i18n import TRANSLATIONS
from outbound_store import (
    normalize_phone_e164,
    normalize_recipient_rows,
    parse_recipients_csv,
    queue_test_call,
    save_campaign,
)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("514 555-0123", "+15145550123"),
        ("(514) 555-0101", "+15145550101"),
        ("1-514-555-0101", "+15145550101"),
        ("+33 1 23 45 67 89", "+33123456789"),
        ("+15145550101", "+15145550101"),
    ],
)
def test_normalize_phone_ok(raw, expected):
    assert normalize_phone_e164(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "abc", "555-0101", "+1514555010", "+0123456789"])
def test_normalize_phone_rejects(raw):
    with pytest.raises(ValueError):
        normalize_phone_e164(raw)


def test_rows_are_validated_and_deduped():
    valid, errors = normalize_recipient_rows(
        [
            {"display_name": "A", "phone_e164": "514 555 0101", "consent_type": "express"},
            {"display_name": "B", "phone_e164": "+15145550101"},
            {"display_name": "C", "phone_e164": "123"},
            {"display_name": "", "phone_e164": ""},
            {"display_name": "D", "phone_e164": "4385550000", "do_not_contact": "oui"},
        ]
    )
    assert [v["phone_e164"] for v in valid] == ["+15145550101", "+14385550000"]
    assert valid[0]["consent_type"] == "express"
    assert valid[1]["do_not_contact"] is True and valid[1]["consent_type"] == "none"
    assert [(e["row"], e["error"]) for e in errors] == [(2, "duplicate"), (3, "phone_invalid")]


def test_csv_import_french_headers_semicolon_bom():
    content = (
        "\ufeffNom;Téléphone;Courriel;Langue;Consentement\n"
        "Jean;514-555-0101;j@x.ca;fr;oui\n"
        "John;438 555 0000;;anglais;non\n"
        "Bad;12;;;\n"
        "Dup;+15145550101;;;\n"
        "Old;+15149990000;;;\n"
    )
    valid, errors = parse_recipients_csv(content.encode("utf-8"), existing_phones={"+15149990000"})
    assert [(v["display_name"], v["phone_e164"], v["language"], v["consent_type"]) for v in valid] == [
        ("Jean", "+15145550101", "fr-CA", "express"),
        ("John", "+14385550000", "en-US", "none"),
    ]
    assert [e["error"] for e in errors] == ["phone_invalid", "duplicate", "already_exists"]


def test_csv_without_phone_column():
    valid, errors = parse_recipients_csv("name,email\nA,a@b.c\n")
    assert valid == [] and errors[0]["error"] == "missing_phone_column"


def test_campaign_rdv_type_not_available_yet():
    with pytest.raises(ValueError):
        save_campaign(object(), "c1", {"call_type": "appointment_confirmation"})


def test_test_call_refuses_other_client_and_dnc():
    with pytest.raises(ValueError, match="recipient_other_client"):
        queue_test_call(object(), "c1", {"client_id": "c2", "id": "x", "phone_e164": "+15145550101"},
                        requested_by=None, purpose=None)
    with pytest.raises(ValueError, match="do_not_contact"):
        queue_test_call(object(), "c1", {"client_id": "c1", "id": "x", "phone_e164": "+15145550101",
                                         "do_not_contact": True}, requested_by=None, purpose=None)


def test_outbound_i18n_keys_in_both_languages():
    fr = {k for k in TRANSLATIONS["fr"] if k.startswith("outbound_")}
    en = {k for k in TRANSLATIONS["en"] if k.startswith("outbound_")}
    assert fr and fr == en
    assert "config_section_outbound" in TRANSLATIONS["fr"]
    assert "config_section_outbound" in TRANSLATIONS["en"]


def test_outbound_section_after_transfer_in_config():
    src = Path("views/config.py").read_text(encoding="utf-8")
    assert (
        src.index("config_section_transfer")
        < src.index("config_section_outbound")
        < src.index("config_section_options")
    )


def test_outbound_section_scopes_queries_by_selected_client():
    assert "ctx.selected_client_id" in Path("views/outbound_section.py").read_text(encoding="utf-8")
    store = Path("outbound_store.py").read_text(encoding="utf-8")
    assert store.count('.eq("client_id", client_id)') >= 4
