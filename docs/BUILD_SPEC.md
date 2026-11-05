# Companion build spec

The agreed home for the items in section 6 of the brief. Audience: developers on this codebase.

## Pipeline

```
Telegram -> webhook or --poll -> ingest.save_update (one row per update_id)
         -> worker: harness -> tasks / info / knowledge / qa -> outbox -> Telegram
scheduler.tick (nudges, escalations, rollup) -> outbox
```

The webhook does no model work. Each event runs in one transaction, with one exception:
safety keyword alerts commit first, so they survive a model failure.

## Duplicates, double taps and edits

- `events.update_id` is unique, so a repeated delivery is dropped.
- `outbox.dedupe_key` is unique, so a retried event cannot message anyone twice.
- A tap changes state under a row lock. A second tap finds the state moved and does nothing.
- An edit is stored with `edit_of` pointing at the original. It does not change tasks
  (open question 6).

## Button verification

Button data holds only a kind, an id and an action. On each tap, `harness._tap_*` loads the
object and checks the tapper's company, and that this person may act: the approver on a
pending action, the assignee, the owner, or the rights in `access.py`.

## Failed DMs

The queue honours `retry_after` on a 429 and backs off on other transient errors. A 400 or 403,
a person who never started the bot, or five failed attempts creates a `failed_delivery`
review item. Safety messages go first, and long messages are split.

An event that fails is retried after 30 seconds, 2 minutes and 8 minutes. A final failure
creates a `processing_failed` review item and tells the team's supervisor, or the owner.

## Admin endpoints

HTTP Basic with `ADMIN_API_KEY`. This is one shared key for the POC, so it does not say which
admin acted. All routes are under `/admin`; the page is `GET /admin/{company_id}`.

People are managed under `/admin/{company_id}/people`: list, add, edit roles and flags,
start link, approve, deactivate and reactivate. Deactivating sets `people.status` to
`inactive`, which removes access everywhere `status == "active"` is checked and keeps every
record. The only active owner cannot be deactivated or demoted.

Browsers resend Basic credentials automatically, so any request other than GET is refused
when its `Origin` or `Sec-Fetch-Site` header shows another site. curl sends neither.

## Group posts

Everything personal goes by DM. With `policy.group_replies` switched on, the bot also posts
in groups, never with buttons:

- **Task updates.** Created, changed and closed, only in the group the task's first source
  event came from (`tasks.origin_group`). A task given by DM is never posted.
- **Answers.** Only when the bot is @mentioned or replied to. The answer uses the asker's
  rights as in a DM. It is posted in the group only if every cited item is worker-level, not
  restricted, covers all the group's teams and is visible to each active member; otherwise
  the answer goes by DM and the group gets a fixed note. Refusals and empty answers always
  take the DM path, so the group cannot tell them from a private answer.

## Consent

Until `companies.consent_at` is set, group messages are stored without content. Unmapped
groups are treated the same way. Set it with `POST /admin/{company_id}/consent`.

## Retention and deletion

Not implemented (decision 13). When decided, deletion must cover `events`, stored files,
`knowledge_items`, `task_history` and `info_items.history`.

## Knowledge layer

- **Versioning.** A document is matched to earlier versions by `document_key`, which the model
  extracts. Verification, not upload, supersedes older versions.
- **Supersession.** Verifying a version marks older ones and their items `superseded`, closes
  their discrepancies and flags open tasks whose title mentions the key.
- **Discrepancies.** A chat claim that conflicts with a verified item becomes `disputed` and is
  raised to verifiers who can see that item. It can never be promoted; only a verified
  document resolves it.
- **Access inheritance.** Chunks copy the document's label. Learned items take the group's team,
  or a supervisors-plus-sender label for DMs. `access.narrowest` combines labels and never widens.

## Replay tests

`tests/test_demo.py` is D1 to D13, `tests/test_internal.py` is 8B plus this file's cases, and
`tests/test_regressions.py` holds one test per defect in `docs/QA_TEST_PLAN.pdf`.
Both use scripted AI, so they prove the logic and not model accuracy. `pytest -m live` runs real
Gemini on a few phrases. The labelled replay set from pilot recordings does not exist yet.
