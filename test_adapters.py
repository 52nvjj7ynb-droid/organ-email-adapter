"""Unit tests for the reabsorbed send-adapter edges (adapters.py).

The Gmail seam is injected (no google libs imported); the SMTP seam uses a
fake smtp_factory. Both edges are exercised end-to-end with the `prepared`
dict the organ produces. Stdlib-only.
"""
from __future__ import annotations

import base64
import smtplib

import adapters
import organ


def _prepared(**over):
    r = organ.decide({"email": {
        "to": "alice@example.com", "subject": "Hi", "html": "<p>x</p>",
        **over.pop("email_extra", {}),
    }}, over.pop("context", None))
    return r["prepared"]


# --------------------------------------------------------------------------- #
# gmail_send_adapter
# --------------------------------------------------------------------------- #
def test_gmail_adapter_sends_and_maps_ids():
    seen = {}

    def send_message(raw):
        seen["raw"] = raw
        return {"id": "msg-1", "threadId": "thr-1"}

    prepared = _prepared()
    res = adapters.gmail_send_adapter(prepared, send_message)
    assert res["ok"] is True
    assert res["transport"] == "gmail_api"
    assert res["message_id"] == "msg-1"
    assert res["thread_id"] == "thr-1"
    # the injected seam got the exact base64url payload
    assert seen["raw"] == prepared["raw"]


def test_gmail_adapter_handles_send_exception():
    def boom(raw):
        raise RuntimeError("HttpError 400")

    res = adapters.gmail_send_adapter(_prepared(), boom)
    assert res["ok"] is False
    assert "HttpError 400" in res["error"]


def test_gmail_adapter_missing_raw():
    res = adapters.gmail_send_adapter({"transport": "gmail_api"}, lambda raw: {})
    assert res["ok"] is False
    assert "raw" in res["error"]


# --------------------------------------------------------------------------- #
# smtp_send_adapter
# --------------------------------------------------------------------------- #
class _FakeSMTP:
    """A minimal stand-in for smtplib.SMTP used as a context manager."""
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.calls = []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self):
        self.calls.append("starttls")

    def login(self, username, password):
        self.calls.append(("login", username, password))

    def sendmail(self, sender, to, msg_bytes):
        self.calls.append(("sendmail", sender, to, msg_bytes))


def _smtp_prepared():
    r = organ.decide({"email": {
        "to": "client@x.example", "subject": "Hi", "html": "<p>x</p>",
        "smtp_config": {
            "host": "smtp.x", "port": 587, "username": "u@x", "password": "pw",
            "from_email": "noreply@x", "from_name": "X",
        },
    }})
    return r["prepared"]


def test_smtp_adapter_sends_with_starttls_and_login():
    _FakeSMTP.instances.clear()
    prepared = _smtp_prepared()
    res = adapters.smtp_send_adapter(prepared, smtp_factory=_FakeSMTP)
    assert res["ok"] is True
    assert res["transport"] == "tenant_smtp"
    inst = _FakeSMTP.instances[-1]
    assert inst.host == "smtp.x" and inst.port == 587
    assert "starttls" in inst.calls
    assert ("login", "u@x", "pw") in inst.calls
    # sendmail got the decoded MIME bytes for the resolved sender + recipient
    sm = [c for c in inst.calls if c[0] == "sendmail"][0]
    assert sm[1] == "noreply@x"
    assert sm[2] == ["client@x.example"]
    assert sm[3] == base64.urlsafe_b64decode(prepared["raw"])


def test_smtp_adapter_port_25_skips_starttls():
    _FakeSMTP.instances.clear()
    r = organ.decide({"email": {
        "to": "c@x", "subject": "s", "html": "h",
        "smtp_config": {"host": "h", "port": 25, "username": "u", "password": "p"},
    }})
    res = adapters.smtp_send_adapter(r["prepared"], smtp_factory=_FakeSMTP)
    assert res["ok"] is True
    assert "starttls" not in _FakeSMTP.instances[-1].calls


def test_smtp_adapter_incomplete_config():
    prepared = {"transport": "tenant_smtp", "raw": "x",
                "smtp_config": {"host": "h"}}  # no username/password
    res = adapters.smtp_send_adapter(prepared, smtp_factory=_FakeSMTP)
    assert res["ok"] is False
    assert "Incomplete SMTP" in res["error"]


def test_smtp_adapter_no_config():
    res = adapters.smtp_send_adapter({"transport": "tenant_smtp", "raw": "x"})
    assert res["ok"] is False
    assert "not configured" in res["error"]


def test_smtp_adapter_handles_smtp_exception():
    def factory(host, port, timeout=None):
        raise smtplib.SMTPException("connect refused")

    res = adapters.smtp_send_adapter(_smtp_prepared(), smtp_factory=factory)
    assert res["ok"] is False
    assert "SMTP send failed" in res["error"]


def test_organ_with_real_smtp_adapter_injected():
    """End-to-end: organ.decide dispatches through the real smtp adapter
    (with a fake transport) — the dry-run becomes a real send."""
    _FakeSMTP.instances.clear()

    def adapter(prepared):
        return adapters.smtp_send_adapter(prepared, smtp_factory=_FakeSMTP)

    r = organ.decide({"email": {
        "to": "c@x", "subject": "s", "html": "h",
        "smtp_config": {"host": "h", "port": 587, "username": "u", "password": "p"},
    }}, {"send_adapter": adapter})
    assert r["output"]["sent"]["ok"] is True
    assert r["output"]["sent"]["simulated"] is False
