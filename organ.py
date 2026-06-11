#!/usr/bin/env python3
"""
Email Adapter Organ — the discovery system's email IO seam.

Sends an email (magic link / transactional / notification). This is the
**pure core** of the IO seam: ``decide()`` validates the outbound email,
resolves the From identity, selects the transport, and builds the
wire-ready RFC-5322 MIME message — then hands the prepared message to an
**injected send adapter edge** for the actual dispatch. The network I/O
lives in the adapter (``adapters.py`` — the reabsorbed Gmail-API / tenant-
SMTP edges), **never inside ``decide()``**. Per the connection standard:
*decide() PURE — Claude / IO via adapter edges, not inside.*

Reabsorbed from discovery-engine ``app/services/gmail_mailer.py`` — its
proven logic, not its monolith wiring:

  * ``_build_raw`` + ``_add_standard_headers`` — the RFC-5322 MIME build and
    the spam-quieting transactional headers (Reply-To + mailto-only
    List-Unsubscribe). Carried over verbatim in spirit, but with a
    **content-derived boundary** so the build is byte-deterministic (the
    stdlib default boundary is ``random``-seeded, which would make the pure
    core non-deterministic).
  * ``send_email`` sender / From-name resolution priority (explicit
    ``from_*`` override → brand-derived → config default).
  * tenant-SMTP transport selection (``_should_use_tenant_smtp``) and its
    From resolution (``_send_via_tenant_smtp``).

Left behind (the spine's job, reached via the adapter edge — see
``adapters.py``): the Gmail OAuth credential refresh + ``googleapiclient``
send, the ``smtplib`` connect/login/send, ``flask.g`` / ``current_app`` /
``SystemConfig`` / ``Tenant`` reads, and the audit-event write. The organ
takes everything it needs as JSON (``state.email``) plus knobs / the send
edge via ``context``; it imports no Google libs, opens no socket, reads no
env, touches no clock that affects the output.

Contract (see CONTRACT.md):

  INPUT state: {
    "email": {                       # EmailOut — the email to send.
      "to":        "user@example.com",   # required; recipient address.
      "subject":   "Your sign-in link",
      "html":      "<p>...</p>",
      "text":      "...",            # optional plain-text alternative.
      "from_name": "Tim",            # optional — per-persona From routing.
      "from_email":"jules@dfa.com",  # optional — From address override.
      "transport": "gmail_api",      # optional — "gmail_api" | "tenant_smtp".
      "smtp_config": {...}           # optional — white-label tenant SMTP.
    }
  }

  INPUT context (knobs + the send edge — NOT wiring ports): {
    "send_adapter": <callable>,      # OPTIONAL edge: prepared -> SendResult-ish.
                                     # When absent, decide() runs DRY — it
                                     # prepares the message but does not send
                                     # (output.sent.simulated = true). The spine
                                     # injects the real adapter (adapters.py).
    "defaults": {                    # OPTIONAL From-resolution fallbacks (the
      "auth_email_from": "...",      # config the monolith read off current_app
      "auth_email_from_name": "...", # / branding / SystemConfig).
      "connected_email": "...",
      "brand_name": "...",
      "tenant_display_name": "..."
    }
  }

  OUTPUT: {
    "output": { "sent": SendResult },   # the only output port.
    "prepared": { ... } | null,         # wire-ready dispatch artifact (sibling,
                                        # NOT a port): the spine's edge can send
                                        # this when no adapter was wired here.
    "rationale": str,
    "self_metric": { ... }
  }

``decide()`` is pure & fail-safe: on malformed / missing input it returns a
``SendResult`` with ``ok=false`` and an ``error`` — it never raises and
never sends. Stdlib-only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

_VALID_TRANSPORTS = ("gmail_api", "tenant_smtp")
_DEFAULT_SENDER = "no-reply@example.com"


def _str(value) -> str:
    """Coerce to a stripped str, or '' for anything non-string / empty."""
    return value.strip() if isinstance(value, str) else ""


def _send_result(
    *,
    ok: bool,
    transport,
    message_id=None,
    thread_id=None,
    error=None,
    simulated: bool = False,
) -> dict:
    """A SendResult — the single output port shape (see types.json)."""
    return {
        "ok": bool(ok),
        "transport": transport,
        "message_id": message_id,
        "thread_id": thread_id,
        "error": error,
        "simulated": bool(simulated),
    }


def _result(sent: dict, *, rationale: str, decision_path: str, prepared=None) -> dict:
    """Envelope every path returns — always carries output.sent."""
    return {
        "output": {"sent": sent},
        "prepared": prepared,
        "rationale": rationale,
        "self_metric": {
            "decision_path": decision_path,
            "transport": sent.get("transport"),
            "ok": sent.get("ok", False),
            "simulated": sent.get("simulated", False),
        },
    }


def _add_standard_headers(msg: MIMEMultipart, sender: str) -> None:
    """Headers that quiet spam scanners on transactional mail — reabsorbed
    verbatim from gmail_mailer._add_standard_headers. Mailto-only
    List-Unsubscribe (RFC 8058 one-click needs an HTTPS endpoint we don't
    run) + Reply-To matching the sender so replies route home."""
    msg["Reply-To"] = sender
    msg["List-Unsubscribe"] = f"<mailto:{sender}?subject=Unsubscribe>"


def _content_boundary(to: str, subject: str, html: str, text: str | None) -> str:
    """A deterministic MIME boundary derived from the message content.

    The stdlib MIMEMultipart default boundary is ``random``-seeded, which
    would make ``_build_raw`` non-deterministic and break the organ's
    purity guarantee. A content hash gives a stable boundary per message
    that still can't collide with the body it wraps."""
    digest = hashlib.sha256(
        f"{to}\x00{subject}\x00{html}\x00{text or ''}".encode("utf-8")
    ).hexdigest()
    return f"==DFA_{digest[:24]}=="


def _build_raw(
    sender: str, sender_name: str, to: str, subject: str, html: str, text: str | None
) -> str:
    """Build an RFC-5322 MIME message, base64-url encoded for the Gmail API
    (and base64-url decodable to raw RFC-822 bytes for SMTP). Reabsorbed
    from gmail_mailer._build_raw — deterministic boundary added so the pure
    core is byte-stable."""
    msg = MIMEMultipart("alternative", boundary=_content_boundary(to, subject, html, text))
    msg["From"] = f"{sender_name} <{sender}>" if sender_name else sender
    msg["To"] = to
    msg["Subject"] = subject
    _add_standard_headers(msg, sender)
    if text:
        msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


def _select_transport(email: dict) -> str:
    """Pick the delivery transport. Explicit ``email.transport`` wins; else
    tenant SMTP iff a non-empty ``smtp_config`` is present (the monolith's
    ``_should_use_tenant_smtp`` rule, lifted off ``flask.g`` to the email
    payload); else the Gmail API default."""
    declared = _str(email.get("transport"))
    if declared in _VALID_TRANSPORTS:
        return declared
    smtp = email.get("smtp_config")
    if isinstance(smtp, dict) and smtp:
        return "tenant_smtp"
    return "gmail_api"


def _resolve_sender(email: dict, transport: str, defaults: dict) -> tuple[str, str]:
    """Resolve (from_email, from_name) for the chosen transport — reabsorbed
    From-resolution priority. Explicit per-call ``from_*`` (e.g. a drafting
    persona) always wins; then transport-specific fallbacks."""
    if transport == "tenant_smtp":
        smtp = email.get("smtp_config") if isinstance(email.get("smtp_config"), dict) else {}
        sender = (
            _str(email.get("from_email"))
            or _str(smtp.get("from_email"))
            or _str(smtp.get("username"))
            or _DEFAULT_SENDER
        )
        sender_name = (
            _str(email.get("from_name"))
            or _str(smtp.get("from_name"))
            or _str(defaults.get("tenant_display_name"))
        )
        return sender, sender_name

    # gmail_api
    sender = (
        _str(email.get("from_email"))
        or _str(defaults.get("auth_email_from"))
        or _str(defaults.get("connected_email"))
        or _DEFAULT_SENDER
    )
    sender_name = (
        _str(email.get("from_name"))
        or _str(defaults.get("brand_name"))
        or _str(defaults.get("auth_email_from_name"))
    )
    return sender, sender_name


def _normalize_send_result(raw, transport: str) -> dict:
    """Coerce whatever the injected adapter returned into a SendResult.
    Adapters return a dict; anything else is treated as an opaque success
    marker (truthy => ok)."""
    if isinstance(raw, dict):
        return _send_result(
            ok=bool(raw.get("ok", False)),
            transport=raw.get("transport") or transport,
            message_id=raw.get("message_id"),
            thread_id=raw.get("thread_id"),
            error=raw.get("error"),
            simulated=bool(raw.get("simulated", False)),
        )
    return _send_result(ok=bool(raw), transport=transport)


def decide(state: dict, context: dict | None = None) -> dict:
    """Validate + build + transport-select an outbound email, then dispatch
    via the injected ``context['send_adapter']`` edge (or DRY-prepare when no
    adapter is wired). Pure, deterministic, fail-safe — never raises, never
    does I/O of its own."""
    context = context or {}
    defaults = context.get("defaults") if isinstance(context.get("defaults"), dict) else {}

    try:
        email = state.get("email") if isinstance(state, dict) else None
        if not isinstance(email, dict):
            return _result(
                _send_result(ok=False, transport=None,
                             error="no 'email' (EmailOut) object in state — nothing to send"),
                rationale="state carried no EmailOut to send; returning a failed "
                          "SendResult (fail-safe, nothing dispatched).",
                decision_path="no_email",
            )

        to = _str(email.get("to"))
        subject = email.get("subject") if isinstance(email.get("subject"), str) else ""
        html = email.get("html") if isinstance(email.get("html"), str) else ""
        text = email.get("text") if isinstance(email.get("text"), str) else None
        transport = _select_transport(email)

        if not to:
            return _result(
                _send_result(ok=False, transport=transport,
                             error="invalid EmailOut: missing required 'to' (recipient address)"),
                rationale="EmailOut has no recipient ('to'); refusing to build / dispatch.",
                decision_path="invalid_no_recipient",
            )

        sender, sender_name = _resolve_sender(email, transport, defaults)
        raw = _build_raw(sender, sender_name, to, subject, html, text)

        prepared = {
            "transport": transport,
            "to": to,
            "sender": sender,
            "sender_name": sender_name,
            "subject": subject,
            "raw": raw,  # base64url MIME — gmail uses as-is; smtp decodes to bytes
            "smtp_config": email.get("smtp_config") if transport == "tenant_smtp" else None,
        }

        adapter = context.get("send_adapter")
        if callable(adapter):
            try:
                raw_result = adapter(prepared)
            except Exception as exc:  # noqa: BLE001 — adapter failure => failed send
                return _result(
                    _send_result(ok=False, transport=transport,
                                 error=f"send_adapter raised: {exc}"),
                    rationale=f"prepared a {transport} message but the wired send_adapter "
                              f"raised ({exc}); returning a failed SendResult.",
                    decision_path="adapter_raised",
                    prepared=prepared,
                )
            sent = _normalize_send_result(raw_result, transport)
            return _result(
                sent,
                rationale=f"prepared and dispatched a {transport} message to {to} via the "
                          f"wired send_adapter; ok={sent['ok']}.",
                decision_path="dispatched",
                prepared=prepared,
            )

        # No adapter wired — DRY prepare. The spine sends `prepared` via its edge.
        return _result(
            _send_result(ok=False, transport=transport, simulated=True,
                         error="no send_adapter wired — message prepared, not dispatched (dry-run)"),
            rationale=f"prepared a {transport} message to {to}; no send_adapter in context, so "
                      "the message was NOT dispatched (dry-run). Spine should send 'prepared'.",
            decision_path="dry_run",
            prepared=prepared,
        )
    except Exception as exc:  # noqa: BLE001 — fail-safe: never raise out of the organ
        return _result(
            _send_result(ok=False, transport=None, error=f"organ error: {exc}"),
            rationale=f"unexpected organ error ({exc}) — failing safe to a non-sent SendResult.",
            decision_path="decision_error",
        )


def main() -> int:
    path = os.environ.get("ORGAN_INPUT")
    raw = open(path).read() if path else sys.stdin.read()
    try:
        payload = json.loads(raw)
        state = payload["state"]
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"error": f"invalid input: {e}"}), file=sys.stderr)
        return 1
    print(json.dumps(decide(state, payload.get("context")), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
