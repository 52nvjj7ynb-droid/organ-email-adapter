# organ-email-adapter

> STAGE 1 / discovery system · IO organ · born-clean.

The email **IO seam**: send an email (magic link / transactional /
notification). The pure `decide()` validates + builds + transport-selects the
message; the actual network send is an **injected adapter edge** — *decide()
is PURE, IO lives in the adapter, not inside* (per the orchestrator
connection standard).

Reabsorbed from discovery-engine `app/services/gmail_mailer.py`: its proven
logic (RFC-5322 MIME build, spam-quieting transactional headers,
From-resolution priority, tenant-SMTP vs Gmail-API transport selection),
with the monolith wiring (`flask.g`, `current_app`, `SystemConfig`, the
Google OAuth refresh, the audit write) left behind.

## Ports

| dir | name | type | meaning |
|-----|------|------|---------|
| in  | `email` | `EmailOut` | the outbound email to send (required) |
| out | `sent`  | `SendResult` | the send outcome |

Both types are **proposed** by this organ (see `types.json`). The send
adapter is an **edge** (`context['send_adapter']`), not a data port.

## Run it

```bash
# dry-run (no adapter wired) — prepares the message but does not send
ORGAN_INPUT=samples/magic_link.json python3 organ.py
```

```python
import organ, adapters

# real send: wire the Gmail edge (spine owns the credentialed send_message seam)
def send_message(raw_b64):
    return service.users().messages().send(userId="me", body={"raw": raw_b64}).execute()

result = organ.decide(
    {"email": {"to": "alice@example.com", "subject": "Hi", "html": "<p>...</p>"}},
    {"send_adapter": lambda prepared: adapters.gmail_send_adapter(prepared, send_message)},
)
print(result["output"]["sent"])   # SendResult: {ok, transport, message_id, thread_id, error, simulated}
```

## Files

| file | what |
|------|------|
| `organ.py` | pure `decide()` — validate + build + transport-select + dispatch-via-edge |
| `adapters.py` | the reabsorbed IO edges (`gmail_send_adapter`, `smtp_send_adapter`) — NOT imported by `organ.py` |
| `ports.json` | typed port manifest (`email` → `sent`) |
| `types.json` | vendored vocabulary + the two proposed types |
| `check_ports.py` | port-manifest conformance check (stdlib, no network) |
| `test_organ.py` / `test_adapters.py` / `test_ports.py` | test suite |
| `samples/` | shadow-run inputs |
| `CONTRACT.md` | full contract |

## Conformance

CI (`.github/workflows/conformance.yml`) shadow-runs the samples, runs the
port-manifest check, and runs the test suite. All green.

```bash
python3 check_ports.py && python3 -m pytest -q
```
