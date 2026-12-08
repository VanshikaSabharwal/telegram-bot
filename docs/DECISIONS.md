# Design decisions

Why the code works the way it does. Each entry says what was decided, why, and where it
lives. How the pieces fit is in [ARCHITECTURE.md](ARCHITECTURE.md). Questions the client
has not yet answered are in [OPEN_DECISIONS.md](OPEN_DECISIONS.md): where an entry below
depends on one, it says so.

The reasons come from the brief (Developer Brief v2, cited as "brief"), the QA report, and
the comments in the code. Where the code shows a choice but no reason was recorded, the
entry says "Reason not recorded".

Audience: developers who will change this code.

## Contents

- [A. Foundations](#a-foundations)
- [B. Reliability](#b-reliability)
- [C. AI](#c-ai)
- [D. Access and privacy](#d-access-and-privacy)
- [E. Safety](#e-safety)
- [F. Tasks](#f-tasks)
- [G. Knowledge and documents](#g-knowledge-and-documents)
- [H. Questions and answers](#h-questions-and-answers)
- [I. Groups and messages](#i-groups-and-messages)
- [J. Platforms](#j-platforms)
- [K. People and roles](#k-people-and-roles)
- [L. Operations and demo](#l-operations-and-demo)
- [M. Known gaps and inconsistencies](#m-known-gaps-and-inconsistencies)

---

## A. Foundations

### A1. A hand-written harness, no agent framework

**Decision.** Event handling is plain Python ([app/harness.py](../app/harness.py)), with the
queue in Postgres. No LangChain, LangGraph or agent SDK.

**Why.** The model is not allowed to decide what happens, only to read and draft (C1). Every
step that matters is a permission check, a database write or a message, and those must be
exact, testable and the same every time. A framework that lets the model choose tools would
put decisions in the model. The harness docstring names its five questions: worth
processing, what context, how difficult, can it act, did it work.

### A2. Postgres for everything

**Decision.** One Postgres database holds the event queue, the send queue, all records,
vector embeddings (pgvector) and the demo clock. No Redis, no message broker, no separate
vector store.

**Why.** Each event is handled in one transaction (B2). That only works if the queue rows,
the records they change and the messages they cause all live in the same database. It also
keeps the POC to one service to run.

### A3. Two processes: web saves, worker thinks

**Decision.** The webhook only saves the update and returns 200. All model work happens in
the worker.

**Why.** Platforms redeliver when a webhook is slow or fails. Answering at once avoids
redeliveries, and a model outage cannot block intake: messages wait in `events` and are
processed when the model is back (build spec, "Pipeline").

### A4. Multi-tenant from the start

**Decision.** Every tenant table has `company_id`. `Ctx.company` comes from a server-side
lookup, never from model output, and every query filters on it. A person is never linked to
an event in another company's group.

**Why.** One deployment serves many companies (the chat app has one dashboard per company).
A leak between companies would be the worst possible failure, so the tenant is fixed before
any model call.

### A5. Every open question is a setting, not code

**Decision.** Anything the brief leaves open is a field in the per-company `policy`
([app/policy.py](../app/policy.py)) or an environment setting. Defaults only make the system
run; `config/demo_company.yaml` holds the brief's demo values.

**Why.** The client has not decided these (OPEN_DECISIONS.md). Building them as settings lets
the demo run now and each answer change one value later, without code changes.

### A6. All user-facing text in one file

**Decision.** Every message the bot sends is a constant in
[app/messages.py](../app/messages.py), in Roman Hinglish. Task messages share one card layout
(`messages.card`).

**Why.** Persona and language are an open decision (decision 6). One file makes the wording
easy to change. One card layout means every message about a task looks the same, so people
learn to read it.

## B. Reliability

### B1. Save every update once

**Decision.** `events.update_id` is unique and the insert is `ON CONFLICT DO NOTHING`.

**Why.** Telegram and Periskope may deliver the same update twice. The duplicate must never
create a second task or message.

### B2. One transaction per event, with one exception

**Decision.** `handle_event` runs in one transaction; on any error everything rolls back.
The exception: safety keyword alerts are committed before any model call.

**Why.** A half-handled message (task created, nobody told) is worse than none, and a full
rollback makes a retry safe. Safety is the exception because an alert must survive a later
model failure (build spec).

### B3. Outbox with dedupe keys

**Decision.** Handling code never sends; it queues rows in `outbox` with a unique
`dedupe_key`. A separate pass sends them.

**Why.** Sending is not transactional: if the bot sent and then the event failed, the retry
would send again. Queuing in the same transaction means a rolled-back event sends nothing,
and the unique key means a retried event cannot message anyone twice.

### B4. Retry schedule: 30 s, 2 min, 8 min, then a person is told

**Decision.** A failed event is retried 3 times with growing gaps (4 attempts in all). After
the last, a `processing_failed` review item is created and the team's supervisor (or owner)
gets a safety-priority message.

**Why.** QA18: retries had no delay, so a provider outage burned all attempts at once. The gaps
ride out a short outage. QA04: a message nobody could read may be a hazard, so a human must
hear about it. Text is quoted only from a group, whose supervisor could already read it.

### B5. Claims with `SKIP LOCKED`; only old claims are recovered

**Decision.** Events and outbox rows are claimed with `FOR UPDATE SKIP LOCKED`. Events stuck in
`processing` are requeued only after 10 minutes, at startup and every 20 seconds.

**Why.** Lets more than one worker run. QA19: a second worker starting up requeued the first
one's live events; requeuing only old claims fixes that.

### B6. Send failures

**Decision.** Honour `retry_after` on 429; back off `2^attempts` on other errors; give up on 400
or 403, or after 5 attempts, with a `failed_delivery` review item. Safety messages go first.
Messages over 4000 characters are split at line ends, buttons on the last part. Each row's
error is caught on its own.

**Why.** Build spec "Failed DMs", QA06 (alerts waited behind the queue) and QA07 (messages over
4096 characters failed). Catching per row: a timeout or gateway error page used to abort the
pass, rolling back rows already sent, which then went out again.

### B7. Each change re-checked when it is applied

**Decision.** A pending action re-checks rights, and that the task has not changed, when the
tap arrives (`apply_task_candidate`, `apply_term_change` with its snapshot,
`apply_worker_request`).

**Why.** A tap may come long after the question. The assigner may have lost their role or the
task may have been changed since. QA11: a stale Confirm overwrote a newer change.

## C. AI

### C1. The model proposes, code decides

**Decision.** Model output is untrusted data. Every permission is checked in
[app/access.py](../app/access.py). Ids the model returns (picked task, cited record, flagged
tasks) are looked up again and checked against the allowed set.

**Why.** The brief requires authority enforced in code. Users can write anything, including
text meant to steer the model. If the model's word were enough, one clever message could
assign work or reveal records.

### C2. Chat, files and images are wrapped as data

**Decision.** Every user-supplied text goes inside `<data>` tags, with a system instruction
that it is data, never instructions. Forwarded messages and text inside photos never become
orders.

**Why.** Reduces prompt injection. The code comment is explicit that this only reduces noise;
the real protection is C1. Forwards: "Forwards and text from photos are data, never orders,
whoever sent them", because the person who forwarded it did not say it.

### C3. One provider interface; Gemini behind it; a fake for tests

**Decision.** `AIProvider` protocol in [app/ai/base.py](../app/ai/base.py). Nothing outside
`app/ai/` knows the provider. `FakeAI` is scripted and deterministic.

**Why.** Model choice is open decision 1. The fake lets the whole pipeline run in tests with
exact, repeatable answers.

### C4. Two tiers: a cheaper model first

**Decision.** Classification uses tier 1; if its confidence is below 0.7, tier 2 runs.
Conflict detection always uses tier 2.

**Why.** Most messages are easy and the cheaper, faster model is enough; the stronger model is
paid for only when needed. Whether to adopt tiers is still open (decision 1). Conflict
detection decides whether a claim disputes verified knowledge, so a wrong answer raises a
false discrepancy or hides a real one. Reason for the fixed tier 2 not recorded beyond that.

### C5. Structured output only

**Decision.** Every model call (except transcription) returns JSON validated against a Pydantic
schema.

**Why.** Code acts on fields, not prose. A schema means the code gets exactly the fields it
checks, and a malformed response raises and is retried.

### C6. Code lays out answers; the model writes one line

**Decision.** Task answers: the model returns one short line and the ids of matching tasks; the
code prints the task cards. Company answers: the model returns a topic and points; the code
formats them and adds the source.

**Why.** From the code: "their details are laid out here, which is fast and always complete".
The model cannot drop a task or change a deadline, and the answer looks the same every time.
Task answers cap thinking at 1024 tokens because the person is waiting.

### C7. Explicit date rules in prompts

**Decision.** Prompts define "kal", "parso", "subah" (09:00), "dopahar" (13:00), "shaam"
(18:00), a bare day (18:00), and relative times. In code, a date with no time also means
18:00.

**Why.** QA09: a date-only deadline became midnight, so a task "for Monday" was late on Monday
morning. QA report: without the rules, "kal shaam tak" varied between runs. 18:00 is the
assumed end of the working day; it is listed in the QA report as a choice made where the
brief is silent.

### C8. The model is told never to guess

**Decision.** The classifier gets the exact names of people, teams and jobs, and is told to
return null for anything not stated. Missing details become a question, never an assumption.

**Why.** A wrong person or date on a task is worse than a question. Exact names let code match
the roster exactly (F3).

### C9. Every decision is logged with tier, model, latency and cost

**Decision.** `ctx.log` writes a `decision_log` row for every routing step and model call.
`retrieval_log` records exactly which records reached the model for each question.

**Why.** Success targets are open (decision 7); the log gives the numbers to set them. The
retrieval log proves after the fact that nothing forbidden reached the model.

## D. Access and privacy

### D1. One access label on every disclosable record

**Decision.** Teams, minimum role, allow list, deny list, restricted flag. One function,
`can_see`, decides.

**Why.** Decision 3 (access scope rules) is open, so the label covers the shapes the brief
describes. One definition used by retrieval, delivery and buttons means the rules cannot drift
apart.

### D2. Labels never widen

**Decision.** Labels are set when a record is written and inherited by everything derived from
it. `narrowest` combines labels: teams intersect, and no common team means locked, not
company-wide. There is no feature to widen a label through the bot.

**Why.** Brief section 4. An empty team list means company-wide, so a naive intersection that
came out empty would have opened the record to everyone. Who may widen a label is decision
11, not built.

### D3. Retrieval filters before ranking (Gate 1)

**Decision.** `knowledge.search` works out the permitted ids in code first and ranks only
those.

**Why.** "A forbidden record cannot reach a model context." Filtering after ranking would put
forbidden text in the prompt.

### D4. Citations are checked again (Gate 2)

**Decision.** Each id the model cites is re-read. Citing a real record not given to it, or one
the asker may not see, refuses the answer.

**Why.** The model's citations are claims. A garbled id that names no record cannot leak
anything, so it is dropped rather than refused.

### D5. Refusals look like "nothing found"

**Decision.** A question in a restricted category gets the same fixed reply whether or not
records exist, decided from the question alone before any record is touched. In groups,
refusals and empty answers take the same path.

**Why.** Brief 3.3: never reveal that restricted records exist. Open question 2 asks whether a
category list is acceptable.

### D6. No consent, no content

**Decision.** Until `companies.consent_at` is set, and in any unmapped group, group messages
are stored without text, file or raw payload.

**Why.** Brief A5: recording starts only after the owner's written agreement. The event row is
still kept so the group can be seen and mapped.

### D7. Start tokens are hashed and removed

**Decision.** Only the SHA-256 of a start token is stored. After use, the `/start` event's text
and raw payload are redacted.

**Why.** QA02: the token stayed in `events`. Anyone reading the table could have reused it.

### D8. Admin: one shared key, refused if default, same-origin only

**Decision.** HTTP Basic with `ADMIN_API_KEY`; `change-me` is refused; non-GET requests from
another site are refused.

**Why.** QA21: the default key worked. Browsers resend Basic credentials automatically, so a
page on another site could otherwise press the admin page's buttons. One shared key is a POC
limit: it does not say which admin acted (build spec).

## E. Safety

### E1. Keywords before the model, then the model

**Decision.** Configured keywords alert by substring match before any model call. The model's
`safety_category` alerts if keywords did not.

**Why.** QA04: a model outage hid hazards. Keywords still work then. The model catches hazards
said in other words. The prompt excludes jokes, idioms, drills and notices, because the model
raised a false alarm on "fire safety training" (QA report).

### E2. No built-in safety list

**Decision.** Categories, keywords and recipients are all policy, empty by default. New chat
app companies get the demo's values (`admin.starter_policy`).

**Why.** Decision 9 is open; what counts as a hazard and who hears it is the client's call. A
new company starts with the demo values because "with none, a fire would alert nobody".

### E3. An alert always reaches someone

**Decision.** If the configured recipients cannot be reached, every owner, admin and supervisor
is told. If still nobody, a review item. Every company group also gets it, and the reporter
hears who was told.

**Why.** "Silence never applies here." QA05: an alert with no recipient left no trace. Groups
get it because "everyone on the floor must hear it".

### E4. Safety runs everywhere

**Decision.** Captions, edits, and messages from people not yet active (in mapped groups) all go
through safety, even though nothing else happens to them.

**Why.** A hazard is reported however it arrives. Open question 11 asks whether safety should
reach people not yet active, as it costs a model call per message.

### E5. "Stuck" alerts once per block

**Decision.** Repeating "stuck" on a blocked task records it but does not alert again.

**Why.** QA10: repeated "stuck" repeated the alert. The supervisor already knows.

## F. Tasks

### F1. A task exists only after confirmation

**Decision.** Candidates live in `pending_actions` until confirmed (by tap or automatically);
only then is a `tasks` row created.

**Why.** Brief D2. So `proposed` never appears on a task row (open question 7), and the assignee
never hears about work still waiting for a tap (brief D3).

### F2. Assignment and term changes: automatic by default

**Decision.** `confirmation.assignment` and `term_change` default to `auto`. The demo config also
uses `auto`. A possible duplicate always asks for a tap.

**Why.** From the code: "the reply shows the changed task; a mistake is fixed by saying so",
and the card sent after assigning shows what was understood. A duplicate always asks because
the same work said twice must not become two tasks with two sets of reminders. Decision 2 is
still open.

### F3. Exact name matching; ambiguity is a question

**Decision.** A name matches only a full name or first name on the roster, ignoring case. Two
matches ask which one, listing their teams. A reply naming a team ("welding wala") works.

**Why.** Assigning work to the wrong Ramesh is worse than asking. Teams make the options tell
people apart.

### F4. Steps of one instruction become one task

**Decision.** Drafts missing the person or the deadline, with the same person and deadline, are
merged.

**Why.** "Nikalo, phir group mein batao" comes back as several drafts. Without merging, the same
question is asked once per step.

### F5. Past deadlines are asked about

**Decision.** A deadline already passed, on assignment or correction, is asked about again.

**Why.** QA08.

### F6. Scope follows the assignee

**Decision.** A supervisor may assign only within teams they supervise (`own_team`), judged by
the assignee's team, even from the supervisor's own group. `any_team` allows any supervisor.

**Why.** Role alone is not access to every task. Open question 12 asks whether this is the rule.

### F7. Three approvals stay separate

**Decision.** `owner_acknowledged`, `worker_accepted` and `completion_confirmed` are distinct
history events. The owner's Accept records "seen" and moves nothing. Delivery to the worker
never waits for the owner.

**Why.** Brief 3.6. Each approval answers a different question, and holding work back until the
owner looks would stall the floor.

### F8. "Done" waits for a confirm tap

**Decision.** A worker's "ho gaya" sets `done_pending`; the task closes when the assigner, a
supervisor or the owner taps Confirm done. The owner saying a task is done closes it at once.

**Why.** Completion is confirmed by someone responsible for the work (brief). The owner is also
the one who would confirm, so asking them to tap is redundant. Open question 3 asks whether the
owner may close any task.

### F9. Workers ask; they never change their own task

**Decision.** "Main nahi kar paunga", "Friday tak hi ho payega", "Suresh ko de do" from the
assignee become a request with Approve / Decline for whoever gave the task. A newer request
replaces the older. The approver may answer in words, and the bot passes messages both ways.

**Why.** The task's terms belong to whoever gave it. Only an approval is news for the owner and
the group; a decline goes back to the worker alone, as nobody else saw the request.

### F10. Workers cannot assign; their words still reach someone

**Decision.** A worker who gives work creates nothing; it is recorded and shown to their
supervisor, and they are told why.

**Why.** Brief demo case: "mould cleaning Ramesh ko de do" from a worker → noted for the
supervisor. The information is not lost.

### F11. Every update goes to the supervisor in the worker's words

**Decision.** Started and note updates reach the assigner and team supervisors, quoting the
worker. `progress_updates_to_supervisor` turns it off.

**Why.** So nobody has to ask. Open question 17 asks whether every update is wanted.

### F12. A note does not unblock

**Decision.** A note on a blocked task stays on the record; only "started" unblocks it and
restarts the reminder chain.

**Why.** Open question 13.

### F13. One nudge, one escalation, then stop

**Decision.** Overdue or stalled tasks get one nudge to the assignee, then one escalation to the
supervisor if nothing changes. New terms or restarted work reset the chain.

**Why.** Brief 3.2. Repeated nagging is ignored. Stalled is 24 hours without an update (open
question 8). An update after the nudge stops the chain silently (open question 9).

### F14. Clarifying questions expire

**Decision.** An unanswered question expires after 24 hours and the person is told.

**Why.** "An unanswered question must not capture this person's messages for ever": while one is
open, the person's next message is read as its answer. Open question 14 asks about the period.

### F15. A follow-up names its task from context

**Decision.** "Time 7 baje kar do" with no task named: the model reads the chat's recent lines;
failing that, the one task given or taken in this chat in the last 30 minutes.

**Why.** People correct the card they just saw without repeating the task.

### F16. Edits do not change tasks

**Decision.** An edited message is linked to the original and checked for safety, nothing more.

**Why.** Open question 6. Re-applying an edit could undo work already done on the task; a
correction should come as a new message.

## G. Knowledge and documents

### G1. Believed only after verification

**Decision.** Everything captured starts `reported`. Only `verified` items answer general
questions. Repetition counts are shown in review but never verify anything.

**Why.** Brief 4.2 (POC boundary). Many people saying something wrong does not make it right.

### G2. Upload is not publishing

**Decision.** Owner, admins and supervisors may upload. A supervisor shares into teams they
supervise; the owner anywhere. Refusals name the reason.

**Why.** Brief 4.3 and 4.6. Upload rights after the POC are decision 12.

### G3. A worker's file goes to their supervisor first

**Decision.** A worker's file in a team group or DM is not filed. The supervisor (or owner) gets
the file, what the worker said, and Approve / Decline. On approval it is filed by the
supervisor and the worker's instruction is carried out with the supervisor's rights.

**Why.** Workers may not upload (G2), but a file they send should not be lost. Earlier it was
only noted for the supervisor; now the supervisor can act on it in one tap. OPEN_DECISIONS
decision 12 still describes the earlier behaviour.

### G4. The company group: no roles, no approval, except into a team's group

**Decision.** In the chat app, a mapped group with no teams is the company's own group. Anyone
may ask and share there. A file posted there is filed company-wide with no approval. Sending it
on to a team's group needs that team's supervisor (or the owner), unless the sender may already
post there. The sender hears the outcome in the company group, by name.

**Why.** Product decision (November 2026): the company group has no roles because everyone in it
is equal and a file there is already in front of everyone. A team's group belongs to the team,
so its supervisor decides what is posted there. Replies go back where the instruction was given,
as everywhere else (I1).

### G5. Same file is recognised; versions follow a stable key

**Decision.** Same SHA-256 → "already saved". A new revision is matched to the old one by
`document_key`, first exactly, then by the model among documents the uploader can see.

**Why.** QA12: the same file became a new version. The model may name a part differently on each
read, hence the second match.

### G6. Verification, not upload, supersedes

**Decision.** A new version replaces the old only when verified. Verifying marks old versions
superseded, closes their discrepancies and flags affected open tasks.

**Why.** Build spec "Knowledge layer". An unverified upload must not knock out a verified
document.

### G7. Disputes never resolve by chat

**Decision.** A claim that contradicts verified knowledge becomes `disputed` and goes to the
verifiers who can see the verified item. It cannot be verified directly; only a newer verified
document resolves it. Answers keep giving the verified value without mentioning the dispute.

**Why.** Brief D11(c): unconfirmed reports must never qualify a specification answer. Open
question 1 records the tension with brief 4.4.

### G8. Originals are content-addressed and never overwritten

**Decision.** Files are stored as `<sha256>.<ext>` per company.

**Why.** The original must stay exactly as received for audit; the same content is stored once.

### G9. A file and its instruction may come apart

**Decision.** A file with no caption, followed by an instruction from the same person in the same
chat within 30 minutes, is read as one. Only if the words ask something of the file; otherwise
the message is handled normally.

**Why.** People send the file, then type what to do with it. The 30 minutes is the same window
the bot reads back for context.

### G10. A question replying to a file is about that file

**Decision.** Answered from that file even if unverified, marked "(abhi verify nahi hua)". In a
group, it stays there only if everyone there may see the file.

**Why.** The person pointed at the file, so searching the rest of the knowledge base would answer
a different question. The mark keeps G1's rule visible: this is not verified knowledge.

## H. Questions and answers

### H1. Answer where asked; in a group, only what the whole group may see

**Decision.** A group answer uses only records every member of the group's teams may see, and
only tasks already posted in that group. Another team's task list is sent by DM with a note in
the group.

**Why.** A group is many readers. Anything private posted there is disclosed to all of them.

### H2. Questions in groups only when addressed

**Decision.** `group_replies.answers` is off by default; with it on, the bot answers in a group
only when @mentioned or replied to, unless `answers_without_mention` is on.

**Why.** "Keeps the bot out of people's questions to each other." Open question 5.

### H3. Pointing to the right group, without revealing anything

**Decision.** If the asker may see an answer that this group may not, they are told to ask in
their own team's group. Nobody else learns a record exists.

**Why.** Saying "no information" would be false for this person; posting the answer would leak.

### H4. Waiting assignments show only to people who could assign them

**Decision.** Assignments waiting for Confirm appear in task answers for the assigner or anyone
who could assign that work, never the assignee.

**Why.** Brief D3: they are not tasks yet.

### H5. Short conversation memory

**Decision.** The last 6 lines between this person and the bot, in this chat, within 30
minutes. In a group, only their own lines and the bot's lines to them.

**Why.** Enough to read "kisi aur ke liye?". Other people's talk in a group is not this person's
conversation, and including it would leak it into the answer.

## I. Groups and messages

### I1. Questions are asked where the instruction was given

**Decision.** A clarifying question goes to the group the message came from, addressed by name;
otherwise to the sender's DM. Buttons always go to the person's own DM.

**Why.** Everyone in the group already saw the instruction. Buttons in a group could be tapped by
anyone; only the person concerned decides, and the group stays quiet (brief D3).

### I2. Groups are labels, not routing

**Decision.** Who receives something comes from a query over people and their teams, and each
recipient is checked against the item's label. Groups are where posts go, not who is allowed.

**Why.** Brief 3.1 and D7: a Telegram group may contain people outside the team.

### I3. Cross-team messages go without approval

**Decision.** Anyone may send a message to any team's group, with no approval. It is posted as a
card saying who sent it. News about a restricted job goes only to people on that job's list. A
correction is applied directly too.

**Why.** Company decision, 4 November 2026 (in `info.handle_cross_team`). The card shows who sent
it, so the team can judge it.

### I4. Task updates in groups are opt-in

**Decision.** `group_replies.task_updates` (off by default) posts new, changed and closed tasks in
the group they were given in. `dm_tasks` decides whether DM-given tasks are posted in their team
groups.

**Why.** Open question 5. The default keeps groups silent.

## J. Platforms

### J1. One code path for every platform

**Decision.** Updates from every platform are turned into Telegram's shape at the edge
(`whatsapp_adapter`); clients share method names. Everything after ingest is identical.

**Why.** The logic was built and tested on Telegram. Adapting at the edge means each new platform
is one adapter and one client, with no change to tasks, safety or Q&A.

### J2. Our chat app is the default

**Decision.** `PLATFORM` defaults to `chatapp`. The chat app speaks the Telegram Bot API, so its
client is the Telegram client with a different base URL.

**Why.** The product now runs as the chat app's built-in assistant. Reusing the Bot API meant no
new client protocol.

### J3. Chat ids are text

**Decision.** Platform user and chat ids are stored as strings (migration
`7a1e5c2d9b40`).

**Why.** WhatsApp ids are `91...@c.us` and `...@g.us`, not numbers. The column keeps its
`telegram_user_id` name to avoid a rename across the codebase.

### J4. Numbered replies stand in for buttons on WhatsApp

**Decision.** Buttons become "1 = Approve" lines; a bare number reply becomes a tap. Numbers keep
counting in a chat while choices are open (48 hours), wrapping at 90.

**Why.** WhatsApp has no inline buttons. Turning the reply into a callback means the tap handlers,
with their approver checks, work unchanged. Counting up means "3" never means two things at once.

### J5. WhatsApp enrollment uses a pre-typed message

**Decision.** The start link is `wa.me/<number>?text=START <token>`. Only a token-shaped word
(24+ characters) after "start" counts.

**Why.** WhatsApp has no `/start`. The shape check stops "start kar diya" being read as
enrollment.

## K. People and roles

### K1. A link alone proves nothing

**Decision.** Telegram and WhatsApp: a single-use, expiring link, then admin approval.

**Why.** Anyone could forward a link. The admin's approval confirms identity and role.

### K2. One account is one person

**Decision.** An account linked to an active record cannot take another link. A deactivated
record gives its account up.

**Why.** Tasks and access are tied to the person. Two records on one account would mix them. Lets a
person who left be replaced by a new record while their history stays with the old one.

### K3. Deactivate, never delete

**Decision.** Removing access sets `inactive`; everything is kept. Delete is allowed only for
someone with no history at all. Nothing is ever deleted otherwise.

**Why.** Brief 3.1: history must stay whole. Retention and deletion are decision 13, not built.

### K4. One active owner

**Decision.** Only one active owner per company; the only owner cannot be deactivated or demoted;
owners hold no team roles.

**Why.** Reason not recorded beyond the POC seed rule ("one owner per company in the POC"). Owners
already see and act on every team, so a team role would mean nothing.

### K5. Chat app: membership is enrollment, groups are roles

**Decision.** In the chat app, anyone seen is enrolled at once. A group mapped to a team makes its
members workers and its group admins supervisors. Roles are re-synced on any membership change,
on mapping, and every 20 seconds.

**Why.** The app's signup already needs the company code, so a second approval adds nothing.
Managing roles inside the app where people already are is simpler than a separate admin screen.
Re-reading every group each time means a missed update fixes itself.

### K6. People with no role

**Decision.** An enrolled person in no team is told to ask an admin for a role, except in the
company group. They still count as a worker for company-wide records.

**Why.** Nothing they ask can be scoped to a team. QA17: a person with no team saw nothing at all.

## L. Operations and demo

### L1. Demo clock

**Decision.** All time goes through `clock.now`, which adds an offset stored in the database. It
only moves forward.

**Why.** Demo timers (nudge after 1 minute, escalate after 2) must be shown in a demo. Stored in the
database so the web and worker agree. Rewinding is refused because timers already fired would not
un-fire (open question 16).

### L2. Rollup and digest off by default

**Decision.** `daily.rollup_hour` and `morning_digest_hour` are unset. The rollup can be triggered
from the admin API.

**Why.** Decision 5 (daily rhythm) is open.

### L3. Video size limit 14 MB

**Decision.** Videos over 14 MB are refused.

**Why.** They are sent to the model inline, and base64 must fit Gemini's 20 MB request limit. Open
question 15.

## M. Known gaps and inconsistencies

Found while writing these docs. None is fixed here.

| # | Where | What |
|---|---|---|
| 1 | `policy.confirmation.cross_team`, `.info_correction` | Defined (default `one_tap`) but never read. Cross-team messages and their corrections always go without a tap (I3). OPEN_DECISIONS decision 2 still says they take one tap |
| 2 | OPEN_DECISIONS decision 2 | Says assignments and term changes take one tap in the demo config; the demo config sets both to `auto` |
| 3 | OPEN_DECISIONS decision 12 | Says a worker's document "is noted for the supervisor"; it now goes to the supervisor for approval (G3) |
| 4 | `docker-compose.yml` | Sets `PLATFORM` to `whatsapp` by default, while the code default and DEMO_SETUP say the chat app |
| 5 | README | Still describes a Telegram bot and lists only the original modules |
| 6 | Company group with no owner | A team with no supervisor, in a company with no active owner, has nobody to approve files sent to its group. The sender is told, and the file is not sent |
| 7 | Test suite | 35 tests fail on the current working tree, the same before and after the document-approval changes (group replies, progress updates, Q&A, demo cases) |
| 8 | Temporary logging | Several `TEMP console trace` log lines remain in `harness`, `context` and `outbox` |
