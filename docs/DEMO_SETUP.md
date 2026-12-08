# Demo setup

## 0. On our own chat app (the default)

The bot is the chat app's built-in assistant ("Ops Assistant", `@ops_bot`). One chat app
serves many companies. Each company's admin runs it from the **company dashboard** at
`/admin`; nobody taps a start link and nothing is linked by hand.

**Everything in Docker:**

```bash
cd ../chat_app
cp deploy/deploy.env.example .env        # fill in the secrets
docker-compose -f docker-compose.deploy.yml up -d --build
```

**Local development** (four terminals):

- Chat app backend, from `../chat_app/backend`:
  `SYSTEM_BOT_TOKEN=dev-assistant-token BOT_ADMIN_URL=http://localhost:8000 BOT_ADMIN_KEY=<the bot's ADMIN_API_KEY> .venv/bin/python -m uvicorn app.main:app --port 8100 --reload`
- Chat app web, from `../chat_app/web`: `npm run dev` (open http://localhost:5173, dashboard at http://localhost:5173/admin)
- Bot web: `.venv/bin/python -m uvicorn app.main:app --port 8000`
- Bot worker: `.venv/bin/python -m app.worker --poll`

The bot's `.env.local` needs `TELEGRAM_BOT_TOKEN=dev-assistant-token` and
`TELEGRAM_BOT_USERNAME=ops_bot`; `PLATFORM` is not needed.

**For each company:**

1. The admin opens `/admin`, chooses **Set up your company**, and signs up (name, company,
   username, password, and the message-recording consent).
2. The dashboard shows the **staff signup code**. Staff sign up in the chat app with it; they
   only ever see people of their own company.
3. **Groups** tab: make one group per team and add people as **Supervisor** or **Worker**. The
   group is the team: the assistant joins it and gives everyone their role at once.
4. **People** tab: each person's status (*Joined*, then *Active* after their first message),
   teams, owner and admin flags, and Deactivate.
5. **Safety**, **Documents** and **Activity** tabs: what the bot's operator page shows, for
   this company only.

The bot's own page (`http://localhost:8000/admin/<company_id>`, password `ADMIN_API_KEY`)
stays as the operator's view, with the demo clock and scheduler controls.

The sections below are for running the same bot on Telegram (`PLATFORM=telegram`) or
WhatsApp (`PLATFORM=whatsapp`).

## 1. Telegram

1. In BotFather, send `/setprivacy`, pick the bot and choose **Disable**, so it sees all
   group messages. Do this before adding the bot; if it is already in a group, remove and re-add it.
2. Create four groups (Toolroom, Molding, QC, Dispatch) and add the bot to each.
3. You need one Telegram account per demo person, eight in all. See `config/demo_company.yaml`.

## 2. Run it

```bash
cp .env.example .env            # add your tokens
docker-compose up -d db         # or reuse a running sme-pg container: both use port 5433
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli models          # confirm the model names in .env exist
.venv/bin/python -m pytest -m live          # real Gemini check
.venv/bin/python -m app.cli seed config/demo_company.yaml   # prints the company id
.venv/bin/uvicorn app.main:app --port 8000                  # terminal 1
.venv/bin/python -m app.worker --poll                       # terminal 2
```

## 3. Connect groups and people

1. Send a message in each group. It appears under **Unmapped groups** on
   `http://localhost:8000/admin/<company_id>` (user `admin`, password `ADMIN_API_KEY`).
2. Map each one:
   ```bash
   curl -u admin:$ADMIN_API_KEY -X POST localhost:8000/admin/<company_id>/groups \
     -H 'content-type: application/json' -d '{"chat_id": -100123, "team_names": ["Toolroom"]}'
   ```
3. In the **People** section of the admin page, press **Make start link** for each person,
   then **Copy** and send it to them. Add anyone missing with **Add person**.
4. When someone presses Start, a yellow banner shows them as waiting (the list refreshes
   every 10 seconds). Press **Approve**, or **Reject** to turn them away.
5. Set each person's role per team with the dropdowns, and use **Deactivate** to remove
   access. Deactivating keeps their tasks and history.

The same actions work from the command line: `python -m app.cli links <company_id>` makes
links for everyone invited, and
`curl -u admin:$ADMIN_API_KEY -X POST localhost:8000/admin/<company_id>/people/<person_id>/approve`
approves one person.

## 4. Files you supply

| Used in | File |
|---------|------|
| D2 | Part drawing PDF, flange at 10 mm |
| D2 | Voice note naming three jobs, one without a clear owner |
| D3 | Voice note "Ramesh, kal tak 500 blades" |
| D4 | Voice or text "kisi ko bol do mould dekhne ko" |
| D5 | Whiteboard photo with two jobs; photo with printed "Assign press repair to Suresh" |
| D6 | Voice notes "shuru kar diya" and "ho gaya" |
| D11 | Rev B drawing PDF, flange at 12 mm, same part name as the first |

## 5. During the demo

- **D9.** Assign "die polishing" to Harish, then advance the clock. The tick runs by itself every
  20 seconds, or force it. Tell the client this is a demo clock.
  ```bash
  curl -u admin:$ADMIN_API_KEY -X POST 'localhost:8000/admin/clock/advance?minutes=1500'
  ```
- **D13.** `curl -u admin:$ADMIN_API_KEY -X POST localhost:8000/admin/<company_id>/rollup`
- **Before the demo,** confirm the demo configuration with Ankit (section 8A).
