# Open decisions

For the next review with Ankit. Nothing here has been decided. Each item is built
configurable, and `config/demo_company.yaml` holds only the brief's demo values.

## From the brief (section 9)

| # | Decision | What the build does today | Where to change it |
|---|----------|---------------------------|--------------------|
| 1 | Models and providers; whether tiers are adopted | Gemini behind an interface. Tier 2 runs only when tier 1 confidence is low | `.env`, `app/ai/` |
| 2 | Confirmation policy | One tap on assignments, term changes, cross-team news and info corrections (the brief's demo config) | `policy.confirmation` |
| 3 | Access scope rules | Team plus minimum role, with allow and deny lists and a `restricted` flag | `app/access.py`, `policy.authority` |
| 4 | Voice replies from the bot | Not built; text only | Not built |
| 5 | Daily rhythm and timers | Demo timers (1 and 2 minutes). Automatic rollup and morning digest are off; mid-day nudge is not built | `policy.timers`, `policy.daily` |
| 6 | Bot persona and language | Placeholder wording in Roman Hinglish | `app/messages.py`, `policy.language_style` |
| 7 | Success targets and pilot sizing | Nothing set; the decision log records tier, latency and cost | - |
| 8 | Owner dashboard | Not built; the admin page is a proof screen only | - |
| 9 | Safety categories and recipients | Demo values: injury, fire or smoke, machine hazard, to team supervisor and owner | `policy.safety` |
| 10 | Who may verify knowledge | Demo: owning team's supervisor, and the owner | `policy.authority.verifiers` |
| 11 | Who may change an access label | No feature exists. Labels are set at write time and cannot be widened through the bot | Not built |
| 12 | Upload rights after the POC | POC boundary: owner, admins and supervisors. A worker's document is noted for the supervisor | `access.can_upload` |
| 13 | Retention and deletion | Not built. Nothing is deleted, including when a person leaves | Not built |

## Questions the build raised

These are gaps or tensions in the brief. The build picks the option below so it can run;
each needs a yes or no.

1. **Disputed answers.** Section 4.4 says answers mention disputed information. Section 4.2
   and D11(c) say unconfirmed reports must never qualify a specification answer. The build
   follows D11: the answer stays "10 mm" with no mention of the dispute, and only the verifier hears about it.
2. **"Nothing found" versus "not allowed".** Section 3.3 forbids revealing that restricted
   records exist. So a refusal depends only on the question's category, decided before any
   record is touched. A restricted record whose category is not on the list gives the normal
   "no confirmed information" reply. Is a category list acceptable?
3. **Owner confirming completion.** The authority table says "assigner or supervisor". The
   build lets an owner confirm only tasks the owner assigned. Should an owner also be able to
   close any task?
4. **Workers sending cross-team news.** The brief does not say. The build records it and shows
   the supervisor; nothing is sent. Should a worker's news reach the other team after a supervisor tap?
5. **Replies in groups.** The diagrams show questions in DMs only. `policy.group_replies` now
   controls two kinds of group post, both off by default and on in the demo config:
   `task_updates` posts a status line (new, changed, closed) in the group a task was assigned
   in, never for a task given by DM; `answers` replies when someone @mentions the bot or replies
   to it, in the group only if every member of the group's teams may see the source, otherwise
   by DM with a note in the group. Are those the right rules?
6. **Edited Telegram messages.** Section 6 needs a rule. The build links the edit to the
   original and checks safety keywords, but does not change tasks. The sender must correct in a new message.
7. **Bare "proposed" state.** Candidates live in `pending_actions` until confirmed, because
   D2 says tasks exist only after confirmation. `proposed` therefore never appears on a task row.
8. **Stalled tasks.** The brief names them without defining them. The build treats 24 hours with no
   update as stalled (`policy.timers.stalled_after_hours`).
9. **Nudging after late progress.** If a worker updates after the nudge, no escalation fires and
   no second nudge is sent, so the task then waits silently. Should the chain restart?
10. **Rollup "done".** Counts tasks closed today plus tasks awaiting confirmation. Should the
    second group be listed as pending instead?
11. **Hazards from people not yet active.** In a mapped group, a pending or unenrolled sender's
    message does nothing else, but a hazard in it still alerts the usual recipients. This costs a
    model call per such message. Should safety reach this far?
12. **Assigning across teams.** Scope follows the assignee: a supervisor's assignment to another
    team's worker is refused and shown to that team's supervisor, even from the supervisor's own
    group. Setting `policy.authority.supervisor_scope` to `any_team` allows it. Is that the rule?
13. **Notes on a blocked task.** A note stays on the record and the task stays blocked; only
    "started" unblocks it and restarts the reminder chain. Should a note unblock it?
14. **Unanswered clarifying questions.** They expire after 24 hours and the sender is told
    (`policy.timers.clarification_expiry_hours`). Is that the right period?
15. **Video and video notes.** Read like a voice note plus a photo: the model transcribes speech
    and describes the scene, and that text goes through safety and classification. Videos over
    14 MB (`max_video_bytes`) are refused, as they are sent to the model inline. Is that limit right?
16. **Rewinding the demo clock.** Negative values are refused, so a demo needs a fresh database to
    restart its timers. Should rewinding be allowed?
17. **Status updates to the supervisor.** When the assignee says "started" or gives any other
    update ("part aane mein 5 din"), the assigner and the team's supervisors get it in the
    worker's own words, and the words are kept on the task. Stuck and done keep their own
    messages. `policy.progress_updates_to_supervisor` turns it off. Is every update wanted, or
    only delays?
