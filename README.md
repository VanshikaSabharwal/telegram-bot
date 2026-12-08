# SME Operations Agent POC

Telegram operations agent for Indian manufacturing SMEs: it reads work groups, turns
assignments into tracked tasks, routes updates privately and answers within each person's
access level. Built from Developer Brief v2.

- `docs/ARCHITECTURE.md`: how the whole codebase works, module by module
- `docs/DECISIONS.md`: why it works that way, decision by decision, and known gaps
- `docs/DEMO_SETUP.md`: how to run it and set up the demo
- `docs/OPEN_DECISIONS.md`: everything not yet decided
- `docs/BUILD_SPEC.md`: companion build spec (brief section 6)
- `technical_flow.drawio`, `user-flow.drawio`: the flows

## Layout

| Path | Purpose |
|------|---------|
| `app/ingest.py` | Saves each Telegram update once |
| `app/harness.py` | Routes every event |
| `app/access.py` | All permission rules |
| `app/tasks.py`, `app/info.py` | Task ledger, corrections, cross-team news |
| `app/knowledge.py`, `app/qa.py` | Company memory, gated answers |
| `app/scheduler.py`, `app/outbox.py` | Reminder chain, rollup, send queue |
| `app/ai/` | Provider interface, Gemini and fake adapters |
| `app/admin.py` | Admin endpoints and page |

## Tests

```bash
docker-compose up -d db
docker-compose exec db psql -U sme -c 'CREATE DATABASE sme_test'
.venv/bin/python -m pytest            # D1 to D13 and 8B, with scripted AI
.venv/bin/python -m pytest -m live    # real Gemini: phrases and full scenarios
.venv/bin/python -m app.evaluate tests/labelled/messages.yaml   # accuracy on the labelled set
```
