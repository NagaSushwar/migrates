# MigrateOS

Moves Jira projects (Cloud or Data Center) into editable Notion databases, then proves what happened to every
issue, field, comment and file in a Loss Ledger that a person signs off.

The lifecycle, one screen each:

1. **Scan:** inventory, with a frozen snapshot that includes change history and web links.
2. **Plan:** fields and what to bring over.
3. **People.**
4. **Check (pre-flight):**
   - compatibility and degradation
   - credentials found in the text
   - Jira permissions
   - workspace limits
   - decisions, with options and a named approver
5. **Write:** a pilot, then the full run, 1–4 issues at a time, resumable, with live metrics.
6. **Verify:** reconciliation; preserved + changed + lost + unverified = items in Jira.
7. **Sign off,** then publish a migration record page in Notion.

How to run a migration: [docs/PLAYBOOK.md](docs/PLAYBOOK.md). What the Notion API taught us:
[docs/PLATFORM_FEEDBACK.md](docs/PLATFORM_FEEDBACK.md).

| Folder | What it is |
|---|---|
| `engine/` | Python engine: Jira sources, safe Notion writes, verification, ledger, reports. See `engine/README.md`. |
| `server/` | Django API around the engine: background jobs with progress and stop, JSON for the UI. |
| `web/` | React + TypeScript app (Vite). |
| `docs/` | Playbook (how to run a migration) and Notion platform feedback. |
| `SPEC.md`, `DESIGN.md` | Product spec and system design. `PRODUCT.md` is the short product brief. |

## Run the web app

```
./dev.sh
```

Then open http://localhost:5180 (ports: `MIGRATEOS_WEB_PORT`, `MIGRATEOS_API_PORT`). Choose **Demo project** and **Simulated Notion** to run the whole flow without any
accounts: scan → plan → people → write → verify → sign off. The demo data is synthetic, with 11 planted problems.

To use real systems, export the secrets in the same shell before `./dev.sh` (they are never typed into the app):

| Secret | For |
|---|---|
| `NOTION_TOKEN` | Writing to a Notion page shared with your integration |
| `JIRA_EMAIL`, `JIRA_API_TOKEN` | Jira Cloud |
| `JIRA_PAT` | Jira Data Center (leave unset for a public instance, read anonymously) |
| `OPENAI_API_KEY` or `OPENROUTER_API_KEY` | AI for unclear fields and the meaning check (optional) |

Data handling: each migration has a policy. **Local only** sends nothing to any AI provider; the engine enforces
it for every agent. Possible credentials are never sent: the AI sees only a masked excerpt and the value's shape.

Docker (one container, data in a volume): `docker compose up --build`, then open http://localhost:8765.

Single-server mode (no Vite): `cd web && npm run build`, then
`cd server && ../engine/.venv/bin/python manage.py runserver 127.0.0.1:8765` and open http://127.0.0.1:8765.

## Tests

`make test` runs everything CI runs (`.github/workflows/ci.yml`): engine tests on Python 3.9 and 3.12, the API
flow, the web build and the container build.

```
cd engine && .venv/bin/python -m pytest -q          # engine
cd server && ../engine/.venv/bin/python manage.py test api   # API, full demo over HTTP
cd web && npx tsc -b --noEmit                        # front-end types
```

State lives in `engine/data/` (SQLite, stored attachments, simulated Notion); set `MIGRATEOS_DATA` to move it.
