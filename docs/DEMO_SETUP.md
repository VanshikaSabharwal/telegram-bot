# Demo setup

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
