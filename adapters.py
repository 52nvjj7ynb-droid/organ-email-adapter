#!/usr/bin/env python3
"""
Send adapter edges for organ-email-adapter — the IO seam itself.

These are the **edges** the organ's pure ``decide()`` delegates to. They
are NOT imported by ``organ.py`` (importing them would pull I/O into the
pure core); the spine wires one into ``context['send_adapter']`` at run
time. Each takes the ``prepared`` dict ``decide()`` produced and returns a
SendResult-shaped dict (``{ok, transport, message_id, thread_id, error}``).

Reabsorbed from discovery-engine ``app/services/gmail_mailer.py`` — the
proven dispatch logic, with the monolith wiring (flask.g, current_app,
SystemConfig, the Google credential refresh, the audit write) stripped out
and replaced by injected seams:

  * ``gmail_send_adapter`` reabsorbs the ``send_email`` /
    ``send_outreach_email`` Gmail-API send. It imports **no** Google
    library — the ``googleapiclient`` ``users().messages().send`` call is
    injected as ``send_message(raw_b64) -> {"id":..., "threadId":...}`` so
    the spine owns the credentials + client and this edge owns only the
    "send this raw + read the ids back" contract.

  * ``smtp_send_adapter`` reabsorbs ``_send_via_tenant_smtp`` for white-
    label tenant SMTP. ``smtplib`` is stdlib, so the connect/STARTTLS/login/
    send is here in full; the ``smtp_factory`` is injectable for tests.

Both are fail-soft: they return ``ok=false`` with an ``error`` rather than
raising, so the organ's SendResult always reflects a clean outcome.
"""
from __future__ import annotations

import base64
import smtplib


def gmail_send_adapter(prepared: dict, send_message) -> dict:
    """Dispatch a prepared ``gmail_api`` message via an injected Gmail-send
    callable.

    ``send_message(raw_b64: str) -> dict`` performs the actual
    ``service.users().messages().send(userId="me", body={"raw": raw_b64})``
    in the spine (which owns the OAuth credentials). It should return the
    Gmail API response dict (``{"id": ..., "threadId": ...}``).
    """
    raw = prepared.get("raw")
    if not raw:
        return {"ok": False, "transport": "gmail_api", "message_id": None,
                "thread_id": None, "error": "prepared message has no 'raw' payload"}
    try:
        resp = send_message(raw) or {}
    except Exception as exc:  # noqa: BLE001 — mirror gmail_mailer's MailerError-on-failure
        return {"ok": False, "transport": "gmail_api", "message_id": None,
                "thread_id": None, "error": f"Gmail refused the message: {exc}"}
    return {
        "ok": True,
        "transport": "gmail_api",
        "message_id": resp.get("id") if isinstance(resp, dict) else None,
        "thread_id": resp.get("threadId") if isinstance(resp, dict) else None,
        "error": None,
    }


def smtp_send_adapter(prepared: dict, smtp_factory=smtplib.SMTP) -> dict:
    """Dispatch a prepared ``tenant_smtp`` message via ``smtplib`` — reabsorbed
    from gmail_mailer._send_via_tenant_smtp, but reading the SMTP config off
    ``prepared`` (no ``Tenant`` model, no ``flask.g``). ``smtp_factory`` is
    injectable so tests pass a fake; production passes ``smtplib.SMTP``."""
    cfg = prepared.get("smtp_config")
    if not isinstance(cfg, dict) or not cfg:
        return {"ok": False, "transport": "tenant_smtp", "message_id": None,
                "thread_id": None, "error": "Tenant SMTP not configured."}

    host = cfg.get("host", "")
    try:
        port = int(cfg.get("port", 587))
    except (TypeError, ValueError):
        port = 587
    username = cfg.get("username", "")
    password = cfg.get("password", "")

    if not host or not username or not password:
        return {"ok": False, "transport": "tenant_smtp", "message_id": None,
                "thread_id": None,
                "error": "Incomplete SMTP configuration — host, username, and "
                         "password are all required."}

    raw = prepared.get("raw")
    if not raw:
        return {"ok": False, "transport": "tenant_smtp", "message_id": None,
                "thread_id": None, "error": "prepared message has no 'raw' payload"}
    msg_bytes = base64.urlsafe_b64decode(raw)
    sender = prepared.get("sender") or username
    to = prepared.get("to")

    try:
        with smtp_factory(host, port, timeout=30) as server:
            server.ehlo()
            if port != 25:
                server.starttls()
                server.ehlo()
            server.login(username, password)
            server.sendmail(sender, [to], msg_bytes)
    except smtplib.SMTPException as exc:
        return {"ok": False, "transport": "tenant_smtp", "message_id": None,
                "thread_id": None, "error": f"SMTP send failed: {exc}"}
    except Exception as exc:  # noqa: BLE001 — connection / TLS / socket failures
        return {"ok": False, "transport": "tenant_smtp", "message_id": None,
                "thread_id": None, "error": f"SMTP send failed: {exc}"}

    return {"ok": True, "transport": "tenant_smtp", "message_id": None,
            "thread_id": None, "error": None}
