# QA report

31 October 2026. Tested against the working tree, which changed during testing: `app/` was
updated at 00:45 with fixes for F01 to F21, by a process outside this QA run. All results
below are from the code after that change.

## Result

All open defects from the first QA pass are fixed. Ready to rehearse the demo on real
Telegram. Not ready for a pilot: the items under "Not tested" remain.

| Check | Result |
|-------|--------|
| Offline tests, including `tests/test_qa.py` | 256 passed, 0 expected failures |
| Live Gemini tests | 14 of 14 passed |
| Labelled messages | 22 of 22 |
| Labelled safety cases | 16 of 16 |
| Repeat runs on real Gemini | "kal shaam tak" 10 of 10, safety cases 48 of 48 |
| Migrations against models | No drift |
| F01 to F21 on the earlier code | All 21 failed, so these tests detect the defects |
| F01 to F21 on the current code | All 21 passed |

## Fixed in this pass

| ID | Issue | Fix |
|----|-------|-----|
| QA01 | `save_update` always returned False | Reports new or duplicate correctly |
| QA02 | Start token kept in `events` | Removed after processing |
| QA03 | Task message with nothing extracted was lost | Supervisor is asked; a worker's goes to the review list |
| QA04 | Outage hid hazards | Demo keywords added; any message that finally fails reaches a supervisor |
| QA05 | Alert with no recipient left no trace | Review item created |
| QA06 | Alerts waited behind the queue | Safety messages go first |
| QA07 | Messages over 4096 characters failed | Long messages are split; buttons stay on the last part |
| QA08 | Past deadline accepted | Sender is asked, on assignment and on correction |
| QA09 | Date-only deadline was midnight | Means 18:00 that day |
| QA10 | Repeated "stuck" repeated the alert | One alert per block |
| QA11 | Stale Confirm overwrote a newer change | Refused if the terms changed since it was shown |
| QA12 | Same file became a new version | Recognised and reported as already saved |
| QA13 | Hidden-team repeat was merged | Repeats count only within the same audience |
| QA14 | No eligible verifier left no trace | Review item created |
| QA15 | Long paragraphs were not chunked | Split at the chunk limit |
| QA16 | Embedding mismatch lost text silently | Raises and retries |
| QA17 | Person with no team saw nothing | Sees company-wide worker records |
| QA18 | Retries had no delay | 30 seconds, 2 minutes, 8 minutes |
| QA19 | Second worker requeued live events | Only claims older than 10 minutes are requeued, and this also runs periodically |
| QA20 | Too-big file got no reply | Sender is told |
| QA21 | Default admin key worked | `change-me` is refused |

Found while verifying the fixes: the clarifying-reply prompt had no date rules, so "kal shaam
tak" varied between runs and was sometimes dropped, and the model raised one false alarm on
"fire safety training". Both prompts are fixed. One passing run does not prove a model
behaviour, so these were re-measured over repeat runs.

Choices made where the brief is silent, for review: the 18:00 end of day, the retry
schedule, and the demo safety keywords (decision 9).

## Not tested

- Real Hinglish voice notes (AIQ-006): the largest remaining risk
- D1 to D13 on real phones (NFR-005)
- Telegram group upgrade with a real group; the automated test passes
- Load, burst and soak (NFR-001 to NFR-003)
- Scanned or handwritten documents (AIQ-007)
- Prompt injection against real Gemini (AIQ-005)
- Fresh `docker-compose` start (CFG-008)
- Coverage was not measured

## How to run

```bash
docker exec sme-pg psql -U sme -d sme -c 'CREATE DATABASE sme_qa'
TEST_DATABASE_URL=postgresql+psycopg://sme:sme@localhost:5433/sme_qa .venv/bin/python -m pytest
```

Use a separate database for each session running tests. Two sessions sharing `sme_test`
deadlocked during this run.
