# organ-email-adapter — Contract

The discovery system's **email IO seam**: send an email (magic link /
transactional / notification). `decide()` is the **pure core** — it
validates the outbound email, resolves the From identity, selects the
transport, and builds the wire-ready RFC-5322 MIME message — then hands the
prepared message to an **injected send-adapter edge** for the actual
network dispatch. *decide() is PURE; IO lives in the adapter edge, never
inside decide()* (per CONNECTORS.md).

Reabsorbed from discovery-engine `app/services/gmail_mailer.py` — the proven
logic (MIME build, spam-quieting headers, From-resolution priority, tenant-
SMTP transport selection), not the monolith wiring (Gmail OAuth refresh,
`googleapiclient`/`smtplib` calls, `flask.g` / `current_app` / `SystemConfig`
reads, the audit write). The dispatch edges themselves are reabsorbed into
`adapters.py`.

## decide(state, context) → result

### INPUT `state`
| key | type | required | meaning |
|-----|------|----------|---------|
| `email` | `EmailOut` | yes | the outbound email to send (see shape below). Missing / non-object → a failed `SendResult` (fail-safe). |

`EmailOut` shape:

| field | type | required | meaning |
|-------|------|----------|---------|
| `to` | str | **yes** | recipient address. Missing → `ok:false` invalid, nothing dispatched. |
| `subject` | str | no | subject line. |
| `html` | str | no | HTML body. |
| `text` | str·null | no | plain-text alternative (attached first when present). |
| `from_name` | str·null | no | From display-name override (per-persona From routing). |
| `from_email` | str·null | no | From address override. |
| `transport` | str·null | no | `"gmail_api"` \| `"tenant_smtp"`. Absent → auto-selected. |
| `smtp_config` | obj·null | no | white-label tenant SMTP config (`host`/`port`/`username`/`password`/`from_email`/`from_name`). Presence auto-selects `tenant_smtp`. |

### INPUT `context` (knobs + the send edge — NOT wiring ports)
| key | meaning |
|-----|---------|
| `send_adapter` | OPTIONAL **edge** callable `prepared -> SendResult-ish dict`. Wire `adapters.gmail_send_adapter` / `adapters.smtp_send_adapter` here. **Absent → dry-run**: the message is prepared but NOT sent (`sent.simulated=true`); the spine dispatches `result.prepared` via its own edge. |
| `defaults` | OPTIONAL From-resolution fallbacks the monolith read off `current_app` / branding / `SystemConfig`: `auth_email_from`, `auth_email_from_name`, `connected_email`, `brand_name`, `tenant_display_name`. |

### OUTPUT `result`
```json
{
  "output": {
    "sent": {
      "ok": false,
      "transport": "gmail_api",
      "message_id": null,
      "thread_id": null,
      "error": "no send_adapter wired — message prepared, not dispatched (dry-run)",
      "simulated": true
    }
  },
  "prepared": {
    "transport": "gmail_api",
    "to": "alice@example.com",
    "sender": "jules@dataflowadvisory.com",
    "sender_name": "DataFlow Advisory",
    "subject": "Your sign-in link",
    "raw": "<base64url MIME>",
    "smtp_config": null
  },
  "rationale": "human-readable explanation",
  "self_metric": { "decision_path": "dry_run", "transport": "gmail_api", "ok": false, "simulated": false }
}
```

| output port | type | meaning |
|-------------|------|---------|
| `sent` | `SendResult` | the send outcome: `{ok, transport, message_id, thread_id, error, simulated}`. The **only output port**. |

`prepared` is a **sibling**, not a port — the wire-ready dispatch artifact
the spine's edge can send when no adapter was wired into the organ.

## Faithful semantics (reabsorbed)
- **Transport selection.** Explicit `email.transport` wins; else `tenant_smtp`
  iff a non-empty `smtp_config` is present (the monolith's
  `_should_use_tenant_smtp` rule, lifted off `flask.g`); else `gmail_api`.
- **From resolution.** Explicit `from_name` / `from_email` (e.g. a drafting
  persona) always win; then transport-specific fallbacks (gmail: defaults
  `auth_email_from` → `connected_email`; smtp: `smtp_config.from_email` →
  `username`). Verbatim priority from `gmail_mailer.send_email` /
  `_send_via_tenant_smtp`.
- **Spam-quieting headers.** `Reply-To` = sender and a mailto-only
  `List-Unsubscribe` — verbatim from `_add_standard_headers`.
- **Byte-deterministic build.** The MIME boundary is **content-derived**
  (sha256 of recipient+subject+html+text), not the stdlib's `random` default,
  so the pure core is byte-stable (same email → identical `raw`).
- **Fail-safe.** Missing `to` → `ok:false` invalid, adapter never called.
  Malformed / missing `email` → `ok:false`. `decide()` **never raises** and
  **never does I/O of its own**.

## The adapter edges (`adapters.py`)
Reabsorbed dispatch, NOT imported by `organ.py`:
- `gmail_send_adapter(prepared, send_message)` — Gmail-API send. Imports no
  Google libs; the `messages().send` call is the injected `send_message`
  seam (spine owns credentials). Returns `{id, threadId}` mapped to
  `message_id`/`thread_id`.
- `smtp_send_adapter(prepared, smtp_factory=smtplib.SMTP)` — tenant SMTP via
  stdlib `smtplib` (connect → STARTTLS unless port 25 → login → sendmail).
  `smtp_factory` injectable for tests.

## Purity
`decide()` imports no Google libs, opens no socket, reads no env, and uses no
clock that affects its output. All inputs via JSON; the send edge is injected
via `context`. Deterministic. Stdlib-only.

## Ports
See `ports.json` (validated against the vendored `types.json` by
`check_ports.py` in CI). This organ **proposes two new types** — `EmailOut`
(input) and `SendResult` (output) — to be upstreamed into the canonical
orchestrator `types.json`.
