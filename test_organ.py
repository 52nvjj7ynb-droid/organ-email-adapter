"""Unit tests for the email-adapter organ's pure decide().

Covers: validation, transport selection, From-resolution priority, the
reabsorbed spam-quieting headers, byte-determinism of the build, the dry-run
(no adapter) path, the injected-adapter dispatch path, and fail-safe
behaviour (never raises). Stdlib-only.
"""
from __future__ import annotations

import base64
import email as _email

import organ


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _decode_raw(prepared):
    """Decode prepared.raw (base64url MIME) back to a unicode string (headers
    + structure; part bodies are base64 Content-Transfer-Encoding)."""
    return base64.urlsafe_b64decode(prepared["raw"]).decode("utf-8")


def _part_bodies(prepared):
    """Parse prepared.raw and return {content_type: decoded_text} for each part."""
    msg = _email.message_from_bytes(base64.urlsafe_b64decode(prepared["raw"]))
    out = {}
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        out[part.get_content_type()] = part.get_payload(decode=True).decode("utf-8")
    return out


def _basic_email(**over):
    e = {
        "to": "alice@example.com",
        "subject": "Hello",
        "html": "<p>Hi</p>",
    }
    e.update(over)
    return e


# --------------------------------------------------------------------------- #
# dry-run (no adapter wired)
# --------------------------------------------------------------------------- #
def test_dry_run_prepares_but_does_not_send():
    r = organ.decide({"email": _basic_email()})
    sent = r["output"]["sent"]
    assert sent["ok"] is False
    assert sent["simulated"] is True
    assert sent["transport"] == "gmail_api"
    assert "dry-run" in sent["error"]
    assert r["prepared"] is not None
    assert r["prepared"]["raw"]
    assert r["self_metric"]["decision_path"] == "dry_run"


def test_prepared_raw_contains_headers_and_body():
    r = organ.decide({"email": _basic_email(text="plain alt")})
    mime = _decode_raw(r["prepared"])
    assert "To: alice@example.com" in mime
    assert "Subject: Hello" in mime
    # both alternatives present (bodies are base64 CTE — decode the parts)
    bodies = _part_bodies(r["prepared"])
    assert bodies["text/html"] == "<p>Hi</p>"
    assert bodies["text/plain"] == "plain alt"


def test_reabsorbed_spam_quieting_headers_present():
    r = organ.decide({"email": _basic_email()})
    mime = _decode_raw(r["prepared"])
    assert "Reply-To:" in mime
    assert "List-Unsubscribe: <mailto:" in mime


# --------------------------------------------------------------------------- #
# transport selection
# --------------------------------------------------------------------------- #
def test_transport_defaults_to_gmail_api():
    r = organ.decide({"email": _basic_email()})
    assert r["output"]["sent"]["transport"] == "gmail_api"


def test_transport_autoselects_tenant_smtp_when_smtp_config_present():
    e = _basic_email(smtp_config={"host": "smtp.x", "username": "u", "password": "p"})
    r = organ.decide({"email": e})
    assert r["output"]["sent"]["transport"] == "tenant_smtp"
    assert r["prepared"]["smtp_config"]["host"] == "smtp.x"


def test_explicit_transport_overrides_autoselect():
    # smtp_config present but transport explicitly gmail_api -> gmail_api wins
    e = _basic_email(transport="gmail_api", smtp_config={"host": "smtp.x"})
    r = organ.decide({"email": e})
    assert r["output"]["sent"]["transport"] == "gmail_api"


def test_unknown_transport_falls_back_to_autoselect():
    e = _basic_email(transport="carrier_pigeon")
    r = organ.decide({"email": e})
    assert r["output"]["sent"]["transport"] == "gmail_api"


# --------------------------------------------------------------------------- #
# From-resolution priority
# --------------------------------------------------------------------------- #
def test_persona_from_name_override_wins():
    r = organ.decide(
        {"email": _basic_email(from_name="Tim")},
        {"defaults": {"brand_name": "DataFlow Advisory", "auth_email_from": "jules@dfa.com"}},
    )
    mime = _decode_raw(r["prepared"])
    assert "From: Tim <jules@dfa.com>" in mime


def test_brand_name_used_when_no_explicit_from_name():
    r = organ.decide(
        {"email": _basic_email()},
        {"defaults": {"brand_name": "Holbeck Logistics", "auth_email_from": "jules@dfa.com"}},
    )
    mime = _decode_raw(r["prepared"])
    assert "From: Holbeck Logistics <jules@dfa.com>" in mime


def test_smtp_sender_resolution_from_config():
    e = _basic_email(smtp_config={
        "host": "smtp.x", "username": "u@x", "password": "p",
        "from_email": "noreply@x", "from_name": "X Co",
    })
    r = organ.decide({"email": e})
    assert r["prepared"]["sender"] == "noreply@x"
    assert r["prepared"]["sender_name"] == "X Co"


def test_default_sender_when_nothing_resolves():
    r = organ.decide({"email": _basic_email()})
    assert r["prepared"]["sender"] == "no-reply@example.com"


# --------------------------------------------------------------------------- #
# determinism
# --------------------------------------------------------------------------- #
def test_build_is_byte_deterministic():
    e = _basic_email(text="alt")
    r1 = organ.decide({"email": e})
    r2 = organ.decide({"email": dict(e)})
    assert r1["prepared"]["raw"] == r2["prepared"]["raw"]


def test_different_content_yields_different_boundary():
    r1 = organ.decide({"email": _basic_email(subject="A")})
    r2 = organ.decide({"email": _basic_email(subject="B")})
    assert r1["prepared"]["raw"] != r2["prepared"]["raw"]


# --------------------------------------------------------------------------- #
# injected adapter (dispatch path)
# --------------------------------------------------------------------------- #
def test_injected_adapter_dispatches_and_maps_result():
    captured = {}

    def fake_adapter(prepared):
        captured["prepared"] = prepared
        return {"ok": True, "transport": "gmail_api",
                "message_id": "m-1", "thread_id": "t-1", "error": None}

    r = organ.decide({"email": _basic_email()}, {"send_adapter": fake_adapter})
    sent = r["output"]["sent"]
    assert sent["ok"] is True
    assert sent["simulated"] is False
    assert sent["message_id"] == "m-1"
    assert sent["thread_id"] == "t-1"
    assert r["self_metric"]["decision_path"] == "dispatched"
    assert captured["prepared"]["to"] == "alice@example.com"


def test_adapter_returning_failure_is_surfaced():
    def fake_adapter(prepared):
        return {"ok": False, "transport": "tenant_smtp", "error": "SMTP send failed: boom"}

    e = _basic_email(smtp_config={"host": "smtp.x", "username": "u", "password": "p"})
    r = organ.decide({"email": e}, {"send_adapter": fake_adapter})
    sent = r["output"]["sent"]
    assert sent["ok"] is False
    assert "boom" in sent["error"]


def test_adapter_raising_is_caught():
    def boom(prepared):
        raise RuntimeError("kaboom")

    r = organ.decide({"email": _basic_email()}, {"send_adapter": boom})
    sent = r["output"]["sent"]
    assert sent["ok"] is False
    assert "kaboom" in sent["error"]
    assert r["self_metric"]["decision_path"] == "adapter_raised"


# --------------------------------------------------------------------------- #
# validation + fail-safe (never raises, always writes output.sent)
# --------------------------------------------------------------------------- #
def test_missing_to_is_invalid_and_not_dispatched():
    calls = []

    def adapter(prepared):
        calls.append(prepared)
        return {"ok": True}

    r = organ.decide({"email": {"subject": "x", "html": "y"}}, {"send_adapter": adapter})
    sent = r["output"]["sent"]
    assert sent["ok"] is False
    assert "'to'" in sent["error"]
    assert calls == []  # adapter never invoked for an invalid email
    assert r["self_metric"]["decision_path"] == "invalid_no_recipient"


def test_no_email_object_fail_safe():
    r = organ.decide({})
    assert "sent" in r["output"]
    assert r["output"]["sent"]["ok"] is False
    assert r["self_metric"]["decision_path"] == "no_email"


def test_none_state_fail_safe():
    r = organ.decide(None)
    assert r["output"]["sent"]["ok"] is False


def test_garbage_state_never_raises():
    for bad in [None, {}, {"email": None}, {"email": 42}, {"email": "str"}, 7, "x"]:
        r = organ.decide(bad)
        assert isinstance(r, dict)
        assert "sent" in r["output"]


def test_every_path_writes_output_sent():
    """Mirror of conformance check #4 — output.sent present on all sample shapes."""
    cases = [
        {"email": _basic_email()},
        {"email": _basic_email(smtp_config={"host": "h", "username": "u", "password": "p"})},
        {"email": {"subject": "no recipient"}},
        {},
    ]
    for state in cases:
        r = organ.decide(state)
        assert "sent" in r["output"]
        assert isinstance(r["output"]["sent"]["ok"], bool)
