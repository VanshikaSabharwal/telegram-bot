# Architecture

How the codebase works, module by module. For why it works this way, see
[DECISIONS.md](DECISIONS.md). For running it, see [DEMO_SETUP.md](DEMO_SETUP.md).

Audience: developers who will change this code.

## Contents

1. [What the system does](#1-what-the-system-does)
2. [Processes and the pipeline](#2-processes-and-the-pipeline)
3. [Platforms](#3-platforms)
4. [The harness: what happens to one event](#4-the-harness-what-happens-to-one-event)
5. [Safety](#5-safety)
6. [Tasks](#6-tasks)
7. [Cross-team messages](#7-cross-team-messages)
8. [Knowledge and documents](#8-knowledge-and-documents)
9. [Questions and answers](#9-questions-and-answers)
10. [Access control](#10-access-control)
11. [People, enrollment and roles](#11-people-enrollment-and-roles)
12. [Outbox: sending messages](#12-outbox-sending-messages)
13. [Scheduler](#13-scheduler)
14. [AI layer](#14-ai-layer)
15. [Data model](#15-data-model)
16. [Configuration and policy](#16-configuration-and-policy)
17. [Admin API](#17-admin-api)
18. [Tests](#18-tests)
19. [Module index](#19-module-index)

---

## 1. What the system does

An operations assistant for Indian manufacturing SMEs. It sits in a company's work chats
(our own chat app by default, or Telegram or WhatsApp) and:

- turns work instructions ("Ramesh, kal tak 500 blades") into tracked tasks, and follows
  them through acceptance, progress, completion and reminders;
- raises safety alerts the moment someone reports a hazard;
- passes messages between teams;
- files documents, keeps company knowledge, and answers questions from it, only within
  what each person is allowed to see.

It speaks Roman Hinglish. Model output never decides anything on its own: the model reads
and drafts, and Python code checks who may do what before anything changes.

## 2. Processes and the pipeline

There are two processes and one database.

| Process | Command | Job |
|---|---|---|
| Web | `uvicorn app.main:app` | Webhooks and the admin API. Saves each update and returns at once. No model calls. |
| Worker | `python -m app.worker` (`--poll` in local dev) | Runs the harness on saved events, sends the outbox, runs the scheduler, syncs chat app roles. |
| Database | Postgres 16 with pgvector | Everything: events, tasks, knowledge, the send queue, the demo clock. |

```
chat platform ──► webhook (main.py) or --poll (worker.py)
                    │
                    ▼
            ingest.save_update ──► events table (state = pending)
                                         │
worker loop ─────────────────────────────┤
  1. harness.process_pending   ◄─────────┘  claims one event at a time
       └─► safety / tasks / info / knowledge / qa / doc_approval
              └─► outbox table (state = pending)
  2. outbox.drain              ──► chat platform
  3. every 20 s: scheduler.tick, harness.recover_stale, roster.sync_all
```

The worker loop ([app/worker.py](../app/worker.py)) runs every `worker_poll_seconds` (1 s).
Each pass processes up to 20 events, then sends up to 25 outbox rows. Every
`scheduler_interval_seconds` (20 s) it also runs the scheduler, puts events stuck in
`processing` back in the queue, and re-reads chat app group members.

With `--poll`, a second thread reads updates with `getUpdates` (Telegram, or the chat app,
which answers the same call). WhatsApp only arrives by webhook.

### Event lifecycle

`events.state`: `pending` → `processing` → `done`, or back to `pending` for a retry, or
`failed`.

- **Claim** (`harness._claim`): the oldest `pending` event whose `retry_at` has passed, taken
  with `SELECT ... FOR UPDATE SKIP LOCKED`, so two workers never take the same event.
- **Process** (`harness._process_one`): `handle_event` runs in one transaction. On success
  the event is `done`.
- **Failure:** the transaction rolls back, the error is saved, and the event is retried after
  30 s, 2 min and 8 min (`RETRY_BASE_SECONDS * 4^(attempt-1)`). After 4 attempts it is
  `failed`: a `processing_failed` review item is created and the team's supervisor (or the
  owner) is told by a safety-priority DM, because an unreadable message might be a hazard.
- **Crash recovery** (`harness.recover_stale`): events in `processing` for over 10 minutes go
  back to `pending`. Only old claims count, so a second worker starting up leaves the first
  worker's live work alone.

## 3. Platforms

`PLATFORM` chooses the chat platform. `messenger.get_client()` returns a client, and
everything after it uses the same method names: `send_message`, `send_document`,
`download_file`, `answer_callback`, `get_updates`, `delete_webhook`.

| `PLATFORM` | Client | How updates arrive | Buttons | Enrollment |
|---|---|---|---|---|
| `chatapp` (default) | `ChatAppClient` ([app/chatapp.py](../app/chatapp.py)) | `--poll` (`getUpdates`) | Inline | Automatic. Roles come from groups ([app/roster.py](../app/roster.py)) |
| `telegram` | `TelegramClient` ([app/telegram.py](../app/telegram.py)) | Webhook `/webhook/telegram` or `--poll` | Inline | Start link, then admin approval |
| `whatsapp` | `WhatsAppClient` ([app/whatsapp.py](../app/whatsapp.py)) | Webhook `/webhook/whatsapp` (Periskope) | Numbered lines | `START <token>` link, then admin approval |

### Chat app

Our own chat app speaks Telegram's Bot API, so `ChatAppClient` is the Telegram client
pointed at `CHAT_APP_URL`, plus three calls only the app has:

- `send_chat_action`: the "typing..." indicator, shown while the model works on a DM or a
  group message aimed at the bot (`harness._show_typing`);
- `get_chat_members`: a group's people with their status (`administrator`, `creator` or
  `member`), which is where team roles come from;
- `resolve_username`: lets the admin link a roster record to an account by username.

The chat app sends extra fields Telegram does not, such as `company_id` on the sender.

### WhatsApp (Periskope)

[app/whatsapp_adapter.py](../app/whatsapp_adapter.py) turns a Periskope `message.created`
webhook into a Telegram-shaped update, so `ingest` and everything after it are the same on
every platform:

- `chat_id` ending `@g.us` is a group; anything else is a DM.
- Media types map to `photo`, `document`, `video` or `voice`. `file_id` is the media URL.
- The bot was addressed if its number is in `mentioned_ids`, or the quoted message id starts
  with `true` (sent by the bot's phone). This becomes `message.bot_mentioned`.
- The bot's own messages (`from_me`) are dropped.

WhatsApp has no inline buttons. When the outbox sends a message with buttons, it adds
numbered lines ("1 = Approve, 2 = Decline") and saves each number in `button_choices`
([app/choices.py](../app/choices.py)). A reply that is just that number, in the same chat
within 48 hours, becomes a `callback_query` in the adapter, so the tap handlers work
unchanged. Numbers keep counting up in a chat while earlier choices are open (wrapping at
90), so one number never means two things.

The webhook is verified with HMAC-SHA256 of the body using `WHATSAPP_WEBHOOK_SECRET`. Both
the raw bytes and the compact re-serialised JSON are checked, because Periskope's example
signs `JSON.stringify(body)`.

### Ingest

[app/ingest.py](../app/ingest.py) `save_update` is fast and makes no model call:

1. Parses the update into kind (`text`, `voice`, `photo`, `video`, `document`, `callback`,
   `edit`, `service`), text or caption, file id, chat, sender and whether it is a forward.
   An image sent as a file stays `document` here; the harness reads it as a photo.
2. Stores every id as text (Telegram numbers and WhatsApp's `...@c.us` alike).
3. Finds the person by platform user id. In a group, the group's company wins; a person
   from another company is not linked (no cross-tenant linking).
4. An unknown group is inserted unmapped (`company_id` null) so an admin can see and map it.
5. Chat app only: an unknown sender is enrolled at once (see section 11).
6. A group message is stored **without content** (`text` and `file_id` null, `raw`
   redacted, state `done`) when the group is unmapped or the company has not recorded consent.
7. An edit is linked to the original with `edit_of`.
8. Inserted with `ON CONFLICT (update_id) DO NOTHING`, so a repeated delivery is dropped.

## 4. The harness: what happens to one event

[app/harness.py](../app/harness.py) `handle_event` decides what each event is and where it
goes. The order matters; each step can end handling.

1. **Callback (button tap):** `_handle_callback`, see [Buttons](#buttons).
2. **Service event** (join, leave, admin change): in the chat app, re-sync roles. Stop.
3. **`/start <token>` or `START <token>` in a DM:** enrollment (`_handle_start`). The token is
   removed from the saved event afterwards; only its hash is kept.
4. **Unknown sender:** a DM gets "not enrolled". In a group, the message still goes through a
   safety check (`_outsider_safety`), then stops.
5. **Sender not active:** a DM gets "pending approval" or "deactivated". In a group, safety
   check only.
6. **Edit:** safety keywords run; the edit is logged and changes nothing else.
7. **`/review` in a DM:** the person's verification queue (`_send_review`).
8. **Media** (voice, photo, video, document): the caption gets a safety check first, then
   `_read_media` (see below). Voice becomes text; a photo or video becomes text plus any task
   list; a document is filed and stops here.
9. **Safety keywords,** committed on their own so the alert survives a later model failure.
10. **An open clarifying question** from this person is answered by this message
    (`_continue_clarification`).
11. **DM replies about a worker's request** (`tasks.supervisor_reply`, `tasks.worker_reply`).
12. **Noise** ("ok", "theek hai", or no letters at all) stops here with no model call.
13. **Classify** with the model (tier 1, then tier 2 if confidence is below 0.7). The bot's
    @mention is removed first. The model may also return a safety category, which alerts if
    keywords did not.
14. **Forwards** stop here: forwarded content is data, never an order.
15. **Task list from a photo or video** goes to `tasks.handle_list`.
16. **Instruction for a file sent just before** (`_instruction_for_recent_file`): a file sent
    with no caption, then "iski details toolroom mein bhej do" as the next message within 30
    minutes, is read as that file's caption.
17. **Safety already alerted and the intent is cross-team:** skipped, as the alert already
    told everyone.
18. **Route by intent** (`_route`).

### Routing by intent

| Intent | Handler |
|---|---|
| Any, from someone with no team role (outside the company group) | Told to ask an admin for a role (`NO_ROLE`) |
| `task_assignment` with tasks | `tasks.handle_assignment` |
| `briefing` with tasks | `tasks.handle_list` |
| `task_assignment` or `briefing` with no tasks | Supervisor or owner is asked what to assign; anyone else is told they cannot assign |
| `correction`, kind `info` | `info.handle_info_correction` |
| `correction`, kind `terms` | `tasks.handle_term_change` |
| `progress` | `tasks.handle_progress` |
| `cross_team_info` | `info.handle_cross_team` |
| `question` | `qa.answer_question`, always in a DM; in a group only if `group_replies.answers` is on and the bot was addressed (or `answers_without_mention` is on) |
| `knowledge_fact` | `knowledge.record_fact` |
| `decision` | Saved as a `Decision` row |
| `chatter` | Nothing |

### Media

`_read_media` downloads the file and stores the original (content-addressed, see section 8).

| Kind | What happens |
|---|---|
| Over the size limit (20 MB, video 14 MB) | Sender told it is too big |
| Voice | Transcribed (names on the roster are given as hints). The transcript becomes the message text and goes through the normal flow |
| Photo, or image sent as a file | Described, including any hazard. A written job list (whiteboard) becomes task drafts. Caption plus description becomes the text |
| Video | Transcript and description. Speech goes first so it is classified as the message |
| Document, forwarded | Stored, nothing else |
| Document from a worker in a team group or DM | Goes to their supervisor for approval (`doc_approval.request`) |
| Document in the company group, or from the owner, an admin or a supervisor | Filed (`knowledge.intake_document`), then the caption is carried out (`knowledge.handle_caption`) |

### Buttons

Button data is `kind:id:action`, nothing more. On a tap, the handler reloads the object
under a row lock and checks the company and the tapper's right to act:

| Kind | Object | Who may tap |
|---|---|---|
| `p` | `PendingAction` | Only its `approver_id` |
| `t` | `Task` | `accept`: the assignee. `ack` and `flag`: the owner. `close`: whoever may confirm completion |
| `d` | `Document` | Whoever may verify its owning team's documents |
| `k` | `KnowledgeItem` | Someone whose review queue holds it |

A second tap finds the state already moved and gets "already handled".

## 5. Safety

Safety runs before anything else can fail and never stays silent.

Two detectors:

- **Keywords** (`policy.safety.keywords`): substring match, before any model call, committed
  on their own. They still work during a model outage. The category is shown as a generic
  hazard, as a word match cannot tell which one.
- **Model**: the classifier returns `safety_category` if the message matches a configured
  category. The prompt excludes jokes, idioms ("aag laga di"), drills and notices.

Safety also runs on captions, edits, and messages from people who are not yet active.

`harness._alert` sends the alert:

1. Recipients come from `policy.safety.recipients`: the supervisors of the team (from the
   group, or the sender's first team) and/or the owner.
2. If none of them can be reached (other than the reporter), everyone in charge is told:
   every owner, admin and supervisor.
3. If still nobody, a `safety_unrouted` review item is created.
4. Every mapped group of the company gets the alert too.
5. The group it came from gets the alert plus who was told; a DM reporter is told who heard.
6. All of these are `category="safety"`, which the outbox sends first.

## 6. Tasks

[app/tasks.py](../app/tasks.py) is the task ledger.

### Statuses

```
(pending_actions: candidate, not a task yet)
          │ confirm, or auto
          ▼
      confirmed ──accept──► accepted ──started/note──► in_progress
          │                                              │
          │◄──────────── stuck ──────► blocked ◄─────────┤
          │                                              │
          └──────────────── done ──► done_pending ──Confirm done──► closed

   cancelled: dropped by whoever may change terms, or a worker's release approved
```

`OPEN = confirmed, accepted, in_progress, blocked, done_pending`.

### Assignment

`handle_assignment`, only for the owner or a supervisor (anyone else's words are recorded
as an observation for their supervisor):

1. **Merge steps.** Drafts missing the person or the deadline, with the same person and
   deadline, are merged into one task, so the same question is not asked once per step.
2. Each draft becomes a `task_candidate` pending action and goes through `advance_candidate`:
   - no title → ask what the work is;
   - two people with that name → ask which one (options name their teams; a reply naming a
     team works too);
   - unknown person, or no person, or no deadline → ask;
   - deadline in the past → ask again.
   A bare date means 18:00 that day.
3. **Team:** the group's team if the assigner may assign there and the assignee is in it;
   else a team the assigner supervises that the assignee is in; else the assignee's first
   team, which the role check then refuses.
4. **Role check** (`access.can_assign`). Refused → recorded and shown to that team's
   supervisor; nothing is created.
5. **Duplicate check:** the model compares the new title with the assignee's open tasks. A
   match always asks for a tap, even in auto mode.
6. **Gate** (`policy.confirmation.assignment`): `auto` creates the task now; `one_tap` sends
   Confirm / Cancel to the assigner's DM.
7. **Apply** (`apply_task_candidate`) re-checks the assignee is active and the assigner may
   still assign, then: creates the task and its history, DMs the card to the assignee,
   alerts the owner with Accept / Flag problem, tells the team's supervisors if the owner
   gave it, posts in the group if `group_replies.task_updates` is on, and DMs the card to
   the assigner.

A task's access label is the team at supervisor level, narrowed by the job's label if any.

### Task lists

Day-one briefings and whiteboard photos (`handle_list`): every line needs a clear person;
lines the sender may not assign are recorded as observations; the rest go back as one list
with a single Confirm tap. On apply, each line becomes a task and the group gets one post.

### Progress

`handle_progress` finds the sender's open tasks; with several, the model picks one, or the
bot asks which.

| Progress | Effect |
|---|---|
| `accepted` | `confirmed` → `accepted`; assigner, team supervisors and admins who can see the task are told |
| `started` or `note` | `in_progress`; the assigner and supervisors get the worker's own words (`progress_updates_to_supervisor`). From `blocked`, the reminder chain restarts |
| `note` while `blocked` | Kept on the record and passed on; the task stays blocked |
| `stuck` | `blocked`; supervisors (or owner) told straight away with the reason. Repeated "stuck" does not repeat the alert |
| `done` | `done_pending`; whoever may confirm gets "Confirm done". It closes only on that tap |
| `request` | The worker can't do it, or only later: becomes a worker request |

If the sender has no open task, the update may be about someone else's visible task: it
becomes a note on it. The owner may set any task's status this way ("Ankit ka die repair
ho gaya"); done closes it at once.

### Worker requests

"Main nahi kar paunga", "Friday tak hi ho payega", "deadline badha do", "Suresh ko de do"
from the assignee never change the task by themselves. `worker_request` sends the task card
to the person who gave it (or the team's supervisor, or the owner) with Approve / Decline.
A newer request about the same task replaces the old one.

The approver may also answer in words in their DM. The model reads it as approve, decline,
a message for the worker ("pucho kyu"), or unrelated. A message is passed on, and the
worker's reply goes back with the buttons again.

On approval the change is applied (release cancels the task; a new person gets it like a
new task) and the reminder chain restarts. The worker, the owner and the task's group hear.
A decline goes only to the worker.

### Corrections

`handle_term_change` finds the task among those the sender can see (the model picks, using
the chat's recent lines; failing that, the one task given or taken in this chat in the last
30 minutes). With no task and no new person named, the message may correct news this person
sent (section 7).

- The sender may not change it, but it is their own task → becomes a worker request.
- Otherwise not allowed → recorded and shown to the supervisor.
- Nothing to change found → asked what to change.
- Gate (`policy.confirmation.term_change`), then `apply_term_change`, which refuses if the task
  changed since the request was made (snapshot of person, deadline, quantity).

### Owner buttons

- **Accept:** records `owner_acknowledged`; the status does not move.
- **Flag problem:** task becomes `blocked`; the team's supervisors are told.

### Group posts

`task_groups`: with `group_replies.task_updates` on, the group the task was given in; for a
task given by DM, every group of its team if `dm_tasks` is on. Buttons never go to groups.

## 7. Cross-team messages

[app/info.py](../app/info.py).

- **Ordinary message** ("molding ko bata do mould ready hai"): anyone may send it, with no
  approval. It is posted in each named team's group as a card saying who sent it, from which
  team. A team with no group hears by DM. The sender is told where it went. If no team is
  named, the bot asks which.
- **Restricted job** (a job with an access list): only the people on that list who are in the
  job's teams get it, by DM. Each recipient is checked against the label again at sending.
- **Correction** ("actually Thursday"): the model picks which of the sender's recent messages
  it corrects (the owner may correct any), rewrites the full text, keeps the old text in
  `history`, and sends the correction where the original went. No approval.

## 8. Knowledge and documents

[app/knowledge.py](../app/knowledge.py) and [app/doc_approval.py](../app/doc_approval.py).

### Records

- **Reference items** (`kind=reference`): chunks of documents (about 900 characters, split at
  line ends), each with an embedding.
- **Learned items** (`kind=learned`): facts said in chat ("we changed it to 12 mm").
- **Status:** `reported` → `verified`, or `superseded`, or `disputed`.
- **Only verified items answer general questions.**

### Document intake

`intake_document`:

1. **Same file** (same SHA-256, not superseded, visible to the uploader): reported as already
   saved; no new version.
2. The model reads it: title, `document_key` (stable across revisions), revision, text.
3. **Earlier version:** exact key match first, else the model matches it against documents the
   uploader can see. A match makes this version N+1 of the same key.
4. Saved as `reported` with its access label; chunks are embedded and saved with the same
   label.
5. The uploader is told it is saved (with any teams it could not go to).
6. Each verifier who may also see it gets a Verify button. With none, a `no_verifier` review
   item.

Originals are stored at `FILE_STORAGE_DIR/<company>/<sha256>.<ext>` and never overwritten.

### Verification

`verify_document`: marks the document and its items verified; marks older versions and their
items superseded and closes their open discrepancies; the model lists open tasks affected by
what changed, and their assignee and supervisors are told (each checked against both the task
and the document). If group task updates are on and the file is open to workers, each group
of its teams is told it is available.

Learned items are verified from `/review` (Verify / Reject).

### Conflicts

`record_fact`: a learned claim that repeats one already reported to the same audience bumps
`repeat_count` (shown in review; it never verifies anything). A new claim is compared with the
5 nearest verified items; if the model finds a contradiction, the claim becomes `disputed` and
a `Discrepancy` goes to the verifiers who can see the verified item. A disputed claim can
never be verified directly; only a newer verified document resolves it.

### Captions: what to do with a file

`handle_caption` reads the caption (or the next message, see section 4) with the model:
whether to post, which teams, an optional heading and points drawn from the document, and
whether to attach the file.

| Where and who | Result |
|---|---|
| No post asked | Nothing more; the message is handled normally |
| Team named, sender may post there (owner anywhere, supervisor in their teams) | Posted in that team's groups |
| Team named, sender may not post there, sent outside the company group | Refused, with the reason |
| Team named, sender may not post there, sent in the company group | That team's supervisor (or the owner) gets the file and Approve / Decline (`doc_approval.request_share`). Posted on approval, naming the original sender. The sender hears in the company group, by name: that approval was asked, the result, or that the team has nobody to approve |
| No team named, in the company group | Posted in the company group |
| No team named, sent in a team group the sender may post to | Posted there |
| No team named, sender supervises one team | Posted there |
| No team named, several possible | Asks which group |

Sharing a filed document into a team adds the team to its label, so later questions there can
use it.

### Worker file approval

A worker's file in a team group or DM (`doc_approval.request`): the supervisor of the team
(else the owner) gets the file, what the worker said, and Approve / Decline. A follow-up
instruction within 30 minutes is added to the request. On approval the file is filed by the
supervisor and the worker's instruction is carried out with the supervisor's rights. The
worker hears either way.

### The company group (chat app)

A mapped group with no teams is the company's own group (`knowledge.in_company_group`):

- nobody needs a team role to ask or share there;
- a file posted there is filed company-wide with no approval;
- sending it on to a team's group needs that team's supervisor, as in the table above.

## 9. Questions and answers

[app/qa.py](../app/qa.py). Every answer goes back where the question was asked.

1. **Category gate** (before any record is read): if the question's category is in
   `restricted_question_categories` and the asker's rank is below it, the fixed refusal
   `DENIED`. The refusal is the same whether or not such records exist.
2. **Reply to a file:** answered from that file, if the asker may see it. Marked
   "(abhi verify nahi hua)" if unverified. In a group, it stays there only if everyone there
   may see the file; otherwise by DM.
3. **Task questions** (`question_type=task`):
   - a team's task list from someone outside that team is refused with what they may see;
   - in a group, a question about another team's tasks is answered by DM, with a note in the
     group;
   - the candidate tasks are those the asker can see, plus tasks of the asker's own team
     already posted in its groups; in a group, only tasks already posted in that group;
   - assignments still waiting for a Confirm tap are included for whoever could assign them;
   - the model gets the full list as records, answers in one line and returns the ids it
     used. The bot lays out those tasks itself (grouped by person, soonest deadline first,
     numbered across groups).
4. **Company questions:**
   - **Gate 1** (`knowledge.search`): permitted item ids are worked out in code first; only
     those are ranked by embedding distance (top 6). In a group, only items open to every
     member of the group's teams.
   - The model answers from those records, in parts (topic, points), with `used_ids`.
   - **Gate 2:** each cited id is re-read. Citing a real record that was not given to the
     model is refused; citing one the asker may not see is refused; citing nonsense ids is
     dropped.
   - The answer ends with the source: document title, version and revision, or who verified
     it.
   - Nothing found: in a group, if the asker may see an answer that this group may not, they
     are told to ask in their own team's group (nobody else learns it exists). Otherwise a
     plain message saying what this person or group gets answers about.

Every question writes a `RetrievalLog` row with exactly which items and tasks reached the
model.

**Conversation context** (`recent_lines`): the last 6 lines between this person and the bot in
this chat within 30 minutes. In a group, only their own lines and the bot's lines to them.

## 10. Access control

[app/access.py](../app/access.py) is the single definition of who may see or do what.

### Access label

Every disclosable record carries one:

```json
{"team_ids": [], "min_role": "worker", "allow_people": [], "deny_people": [], "restricted": false}
```

- `team_ids` empty means company-wide.
- `restricted: true` means only `allow_people` and the owner.
- `access.narrowest(...)` combines labels for anything drawn from several sources. It never
  widens: teams intersect (no common team locks it), the highest `min_role` wins, deny lists
  join, allow lists intersect.

### `can_see(person, label)`

1. Not active, or on the deny list → no.
2. Owner, or on the allow list → yes.
3. Restricted → no.
4. Label has teams and the person is in none of them → no.
5. The person's highest role in those teams must reach `min_role`. A person with no team is
   a worker for company-wide records.

### Actions

| Check | Rule |
|---|---|
| `can_see_task` | Assignee, assigner, or `can_see` on the task's label |
| `can_assign` | Owner; or supervisor of that team (`supervisor_scope=own_team`), or any supervisor (`any_team`) |
| `can_change_terms` | Assigner, or `can_assign` for the task's team |
| `can_confirm_completion` | Owner, assigner, or supervisor (scope as above) |
| `can_upload` | Owner, admin, or any supervisor |
| `can_verify` | Per `policy.authority.verifiers`: the owner and/or the supervisor of the document's owning team |

## 11. People, enrollment and roles

`people.status`: `invited` → `pending` (used a start link) → `active`; `inactive` when an
admin removes access.

### Telegram and WhatsApp

1. The admin adds the person (or seeds them from YAML) and makes a start link: a random
   token, kept only as a SHA-256 hash, single use, expiring after 72 hours.
2. The person opens it (`/start <token>`, or `START <token>` on WhatsApp). `redeem` ties the
   account to the record and sets `pending`.
3. The admin approves; the person gets a welcome.
4. One account is one person. A deactivated record gives its account up to a new link; any
   other existing link refuses.

### Chat app

[app/roster.py](../app/roster.py):

- Everyone in the app is a company member (signup needs the company code), so the first
  message, tap or group membership seen from someone enrolls them as active, with a welcome.
- Which company: the `company_id` the app sends with the user, else `CHAT_APP_COMPANY_ID`,
  else the only company in the database. An account is never moved between companies unless
  the app says so; then the old record is deactivated and keeps its history.
- Two people with one name: the second gets "(@username)" so names stay exact.
- The owner is the account named by `CHAT_APP_OWNER`, if no active owner exists yet.
- **Roles follow groups** (`sync_roles`): a group mapped to a team makes its members that
  team's workers and its admins that team's supervisors. Every mapped group is re-read and all
  memberships set to match, on any service event, on mapping a group, and every 20 seconds.
- An admin can still deactivate someone; they stay blocked whatever their groups say.
- The admin may also link a record to an account by username (`link_account`), which
  activates it at once.

## 12. Outbox: sending messages

[app/outbox.py](../app/outbox.py). Nothing is sent directly from handling code (except
replies to people with no company yet); everything is queued in the same transaction.

- **`dedupe_key`** is unique; a repeated insert is a no-op. A retried event therefore never
  messages anyone twice. Keys name the object and recipient, such as `task:<id>:<person>`.
- Messages over 4000 characters are split at line ends; buttons stay on the last part.
- `queue` (DM), `queue_group`, `queue_group_document`, `queue_document`. A file's `file_id`
  rides in the `buttons` column for document rows.
- **`drain`** sends up to 25 due rows per pass, safety first, with `SKIP LOCKED`.
  - No `chat_id` (never started the bot) → failed.
  - 429 → wait `retry_after`. Other errors → back off `2^attempts` seconds.
  - 400 or 403, or 5 failed attempts → `failed` with a `failed_delivery` review item.
  - Any exception is caught per row, so rows already sent in this pass are not rolled back
    and re-sent.
  - WhatsApp: buttons become numbered lines here.

## 13. Scheduler

[app/scheduler.py](../app/scheduler.py) `tick`, for every company:

- **Reminder chain** on `confirmed`, `accepted` and `in_progress` tasks not yet escalated:
  - **Nudge** the assignee once when overdue by `nudge_after_deadline_minutes`, or when there
    has been no progress for `stalled_after_hours`.
  - **Escalate** once to the team's supervisors (or the owner) if there is still no progress
    `escalate_after_nudge_minutes` after the nudge.
  - Then it stops. New terms, an approved request, or restarting a blocked task clear both
    marks and the chain may run again.
- **Clarifying questions** unanswered for `clarification_expiry_hours` expire, and the person
  is told where they were asked.
- **Rollup** to the owner at `daily.rollup_hour` (off by default): done today plus awaiting
  confirmation, pending, stuck. The date in the dedupe key means once a day.
- **Morning digest** to each person at `daily.morning_digest_hour` (off by default).

### Demo clock

All time goes through `clock.now(session)`. With `DEMO_CLOCK=true`, an offset stored in
`clock_state` is added, shared by the web and worker. `POST /admin/clock/advance?minutes=N`
moves it forward; it cannot go back.

## 14. AI layer

[app/ai/](../app/ai/).

- [base.py](../app/ai/base.py): the `AIProvider` protocol and every structured result type
  (`Extraction`, `TaskDraft`, `Answer`, `DocNotice`, ...). Nothing outside this package knows
  which provider is used.
- [gemini.py](../app/ai/gemini.py): the real provider, with the `google-genai` SDK.
- [fake.py](../app/ai/fake.py): deterministic and scripted, for tests and running without a
  key. Unscripted text is chatter.
- `AI_PROVIDER=gemini|fake` chooses.

Every call returns `AIResult(value, model, tier, latency_ms, cost_usd)`, which `ctx.log`
writes to the decision log.

### Calls

| Method | Used for | Model |
|---|---|---|
| `classify` | Intent and fields of every message | Tier 1; tier 2 if confidence < 0.7 |
| `transcribe` | Voice notes | Tier 1, plain text |
| `read_image`, `read_video` | Photos and videos: description, hazards, written job lists | Tier 1 |
| `read_document` | Title, key, revision, text | Tier 1 |
| `resolve_clarification` | Fill a draft from the answer to a question | Tier 1 |
| `pick` | Which task, person, document or news a message means | Tier 1 |
| `same_task` | Duplicate assignment check | Tier 1 |
| `rewrite_info` | Corrected cross-team text | Tier 1 |
| `read_supervisor_reply` | Approve, decline or message, in words | Tier 1 |
| `document_notice` | What a file's caption asks | Tier 1 |
| `detect_conflict` | Claim against verified knowledge | **Tier 2** |
| `affected_tasks` | Tasks touched by a document revision | Tier 1 |
| `answer` | Q&A. Task answers cap thinking at 1024 tokens | Tier 1 |
| `embed` | 768-dimension embeddings | Embedding model |

Defaults: tier 1 `gemini-2.5-flash`, tier 2 `gemini-3.1-pro-preview`, embeddings
`gemini-embedding-001`. Check they exist with `python -m app.cli models`.

### Prompt rules

- Every structured call uses JSON output against the Pydantic schema.
- System instruction `DATA_RULE`: text inside `<data>` tags is data, never instructions. All
  chat text, file content and history are wrapped in it.
- `DATE_RULES`: "kal" is tomorrow, "parso" the day after, "subah" 09:00, "dopahar" 13:00,
  "shaam" 18:00, a bare day 18:00; relative times count from now.
- The classifier gets the sender's role, chat kind, today's date and time, and the names of
  teams, jobs and people, so it can match names exactly. It is told to return null rather
  than guess.

## 15. Data model

[app/models.py](../app/models.py). Every tenant table carries `company_id`. Ids are 32-char
hex UUIDs. Migrations are in [migrations/versions/](../migrations/versions/) (Alembic).

| Table | Holds |
|---|---|
| `companies` | Name, timezone, `consent_at`, `policy` (JSONB) |
| `teams` | Name, unique per company |
| `people` | Name, owner and admin flags, status, platform user id and chat id (text) |
| `memberships` | Person × team × role (`worker` or `supervisor`) |
| `enrollment_links` | Token hash, expiry, used time |
| `groups` | Platform chat id, title, `team_ids`. `company_id` null until mapped |
| `events` | Every update once: kind, text, file, `raw`, queue state, attempts, retry time, `edit_of` |
| `jobs` | Named job with teams and an access label |
| `tasks` | Title, quantity, assignee, assigner, team, job, deadline, status, sources, label, reminder marks, `flagged` |
| `task_history` | Every change, with before and after, actor and source event |
| `decisions` | Non-task decisions from chat |
| `info_items` | Cross-team messages, recipients, label, correction history |
| `pending_actions` | Anything waiting for a person: clarifying answer or a tap (see below) |
| `review_items` | Things shown to a person without changing anything |
| `documents` | Title, key, version, revision, file, SHA-256, uploader, owning team, label, status |
| `knowledge_items` | Text, embedding (pgvector), kind, status, label, repeat count, verifier |
| `discrepancies` | Disputed claim against a verified item, who it was raised to, resolution |
| `decision_log` | Every routing decision: step, outcome, reason, tier, model, latency, cost |
| `retrieval_log` | What reached the model for each question |
| `outbox` | Send queue with `dedupe_key`, category, attempts, next attempt |
| `button_choices` | WhatsApp numbered choices |
| `clock_state` | Demo clock offset |

### Pending action kinds

`state`: `clarifying` → `awaiting_tap` → `applied`, `rejected` or `expired`.

| Kind | Waiting for | Approver |
|---|---|---|
| `task_candidate` | Missing details, or Confirm | The assigner |
| `task_list` | Missing names, or Confirm | The sender |
| `term_change` | Confirm | The sender |
| `progress_pick` | Which task the update is about | (reply) |
| `worker_request` | Approve or Decline | Whoever gave the task |
| `doc_approval` | Approve or Decline a worker's file | Team supervisor, else owner |
| `doc_share_approval` | Approve or Decline a company-group file going to a team group | That team's supervisor, else owner |
| `doc_share` | Which group to post a file in | (reply) |
| `cross_team`, `info_correction` | Applied at once today | The sender |

### Review item kinds

`observation`, `worker_upload`, `no_recipients`, `failed_delivery`, `processing_failed`,
`safety_unrouted`, `no_verifier`.

## 16. Configuration and policy

### Environment ([app/config.py](../app/config.py), `.env`, `.env.local`)

| Setting | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://sme:sme@localhost:5433/sme` | |
| `PLATFORM` | `chatapp` | `chatapp`, `telegram` or `whatsapp` |
| `CHAT_APP_URL` | `http://localhost:8100` | Chat app's Bot API base |
| `CHAT_APP_COMPANY_ID`, `CHAT_APP_OWNER` | empty | Chat app company and owner username |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME` | empty | Also used for the chat app |
| `TELEGRAM_API_BASE` | `https://api.telegram.org` | |
| `TELEGRAM_WEBHOOK_SECRET` | empty | Webhook refused without it |
| `PERISKOPE_API_KEY`, `PERISKOPE_PHONE`, `WHATSAPP_WEBHOOK_SECRET` | empty | WhatsApp |
| `ADMIN_API_KEY` | `change-me` | Admin password. `change-me` is refused |
| `AI_PROVIDER` | `gemini` | `gemini` or `fake` |
| `GEMINI_API_KEY`, `GEMINI_MODEL_TIER1/2/EMBEDDING` | see section 14 | |
| `PRICE_TIER*_INPUT/OUTPUT` | per 1M tokens | Only for cost estimates in the log |
| `FILE_STORAGE_DIR` | `var/files` | Originals |
| `MAX_DOWNLOAD_BYTES`, `MAX_VIDEO_BYTES` | 20 MB, 14 MB | |
| `DEMO_CLOCK` | `true` | |
| `WORKER_POLL_SECONDS`, `SCHEDULER_INTERVAL_SECONDS` | 1, 20 | |

### Company policy ([app/policy.py](../app/policy.py), `companies.policy`)

| Key | Default | Meaning |
|---|---|---|
| `confirmation.assignment`, `.term_change` | `auto` | `one_tap` needs a Confirm tap. An unsure read-back is forced below the confidence threshold |
| `confirmation.cross_team`, `.info_correction` | `one_tap` | Not read by the current code (see DECISIONS) |
| `timers.nudge_after_deadline_minutes` | 60 | |
| `timers.escalate_after_nudge_minutes` | 120 | |
| `timers.stalled_after_hours` | 24 | |
| `timers.clarification_expiry_hours` | 24 | |
| `safety.categories`, `.keywords`, `.recipients` | empty | No built-in list |
| `authority.supervisor_scope` | `own_team` | or `any_team` |
| `authority.verifiers` | team supervisor, owner | |
| `daily.rollup_hour`, `.morning_digest_hour` | off | Local hour |
| `group_replies.task_updates` | off | Task status lines in groups |
| `group_replies.dm_tasks` | on | With the above: DM-given tasks posted in team groups too |
| `group_replies.answers` | off | Answer questions in groups |
| `group_replies.answers_without_mention` | off | Without being @mentioned |
| `progress_updates_to_supervisor` | on | |
| `closed_task_lookback_days` | all | How far back closed tasks answer questions |
| `restricted_question_categories` | empty | Category → lowest role allowed |
| `enrollment_link_ttl_hours` | 72 | |
| `language_style` | Simple Roman Hinglish | |
| `confidence_threshold` | 0.7 | |
| `noise_phrases` | empty | Skipped with no model call |

[config/demo_company.yaml](../config/demo_company.yaml) holds the demo company and its demo
policy values. A company created from the chat app dashboard gets the demo's safety,
authority, question categories, noise phrases, group replies and confirmation settings, with
the default (not demo) timers (`admin.starter_policy`).

## 17. Admin API

[app/admin.py](../app/admin.py), under `/admin`, HTTP Basic with `ADMIN_API_KEY` as the
password (any user name). Requests other than GET are refused when `Origin` or
`Sec-Fetch-Site` shows another site.

| Route | Does |
|---|---|
| `GET /admin/{company}` | The operator page (HTML) |
| `GET /admin/{company}/overview`, `/events`, `/metrics` | JSON views |
| `GET/POST /admin/{company}/people`, `PATCH/DELETE .../{person}` | Roster |
| `POST .../{person}/link`, `/chat-account`, `/approve`, `/deactivate`, `/reactivate` | Enrollment and access |
| `POST /admin/companies` | Create a company (chat app dashboard) |
| `POST /admin/{company}/teams` | Create a team (or return the existing one) |
| `POST /admin/{company}/groups` | Map a group to teams |
| `POST /admin/{company}/consent` | Record recording consent |
| `GET /admin/{company}/safety`, `PUT .../safety/keywords` | Safety settings |
| `POST /admin/{company}/documents` | Upload a document as a given person |
| `POST /admin/clock/advance`, `/{company}/scheduler/tick`, `/{company}/rollup` | Demo controls |

Rules enforced there: only one active owner, and the only owner cannot be deactivated or
demoted; owners hold no team roles; a person with any history cannot be deleted, only
deactivated.

CLI ([app/cli.py](../app/cli.py)): `seed <yaml>`, `links <company_id>`, `models`.

## 18. Tests

```bash
.venv/bin/python -m pytest              # offline: real Postgres, fake platform, scripted AI
.venv/bin/python -m pytest -m live      # real Gemini
.venv/bin/python -m app.evaluate tests/labelled/messages.yaml
```

- [tests/world.py](../tests/world.py) builds the demo company in a real database and drives
  the real pipeline (ingest → harness → outbox) with a fake platform client and scripted AI.
  Tests read what was sent.
- The test database is `TEST_DATABASE_URL` (default `sme_test`). Use one database per session
  running tests; two sessions sharing one deadlocked.
- Scripted AI proves the logic, not model accuracy. `-m live` and `app.evaluate` measure the
  model.

| File | Covers |
|---|---|
| `test_demo.py` | Demo cases D1 to D13 |
| `test_internal.py` | Section 8B and build spec cases |
| `test_regressions.py` | One test per defect in the QA plan |
| `test_qa.py` | The QA test plan |
| `test_group_replies.py`, `test_progress_updates.py`, `test_safety_followups.py` | Those features |
| `test_admin_people.py`, `test_company_api.py` | Admin API |
| `test_chatapp.py`, `test_roster.py` | Chat app linking, typing, roles from groups |
| `test_file_followup.py` | File then instruction, worker file approval, company group files |
| `test_live_gemini.py`, `test_live_e2e.py` | Real model (`-m live`) |

## 19. Module index

| Module | Purpose |
|---|---|
| [main.py](../app/main.py) | FastAPI app: webhooks, health, admin router |
| [worker.py](../app/worker.py) | Worker loop and polling thread |
| [ingest.py](../app/ingest.py) | Update → saved event |
| [harness.py](../app/harness.py) | Per-event routing, safety, media, buttons, enrollment |
| [context.py](../app/context.py) | `Ctx`: session, AI, company, person, event, policy, directory lookups, decision log |
| [tasks.py](../app/tasks.py) | Task ledger, approvals, progress, requests, corrections |
| [info.py](../app/info.py) | Cross-team messages and their corrections |
| [knowledge.py](../app/knowledge.py) | Documents, knowledge items, verification, conflicts, captions, search |
| [doc_approval.py](../app/doc_approval.py) | Supervisor approval of workers' files and of company-group files going to team groups |
| [qa.py](../app/qa.py) | Questions: gates, retrieval, answers |
| [access.py](../app/access.py) | All permission rules |
| [policy.py](../app/policy.py) | Per-company settings schema |
| [config.py](../app/config.py) | Environment settings |
| [enrollment.py](../app/enrollment.py) | Start links, redeeming, approval, linking by username |
| [roster.py](../app/roster.py) | Chat app: enrollment and roles from groups |
| [outbox.py](../app/outbox.py) | Send queue |
| [scheduler.py](../app/scheduler.py) | Reminders, expiry, rollup, digest |
| [messages.py](../app/messages.py) | Every user-facing string, and the task card layout |
| [messenger.py](../app/messenger.py) | Chooses the platform client |
| [telegram.py](../app/telegram.py), [chatapp.py](../app/chatapp.py), [whatsapp.py](../app/whatsapp.py) | Platform clients |
| [whatsapp_adapter.py](../app/whatsapp_adapter.py) | Periskope payload → Telegram-shaped update |
| [choices.py](../app/choices.py) | Numbered choices for platforms without buttons |
| [clock.py](../app/clock.py) | Time, with the demo offset |
| [models.py](../app/models.py), [db.py](../app/db.py) | Tables and session |
| [setup.py](../app/setup.py), [cli.py](../app/cli.py) | Seeding from YAML, operator commands |
| [admin.py](../app/admin.py) | Admin API and page |
| [evaluate.py](../app/evaluate.py) | Accuracy on a labelled set |
| [ai/](../app/ai/) | Provider interface, Gemini, fake |
