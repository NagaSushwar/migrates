# MigrateOS engine

Python engine for MVP 1 (Jira to Notion). Spec: https://claude.ai/artifact/8y8XiwiVvex4puh3sLdBSJ

## Run

```
python3 -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m migrateos synth   --out data/synth        # synthetic Jira project + planted defects
.venv/bin/python -m migrateos extract --migration demo --source data/synth
.venv/bin/python -m migrateos extract --migration acme --jira https://acme.atlassian.net --project PAY   # JIRA_EMAIL + JIRA_API_TOKEN
.venv/bin/python -m migrateos extract --migration oss --jira https://jira.example.org --project ABC --flavor dc  # JIRA_PAT or anonymous
.venv/bin/python -m migrateos extract --migration acme                                  # rescan the same source
.venv/bin/python -m migrateos profile --migration demo
.venv/bin/python -m migrateos plan    --migration demo --ai off
export OPENROUTER_API_KEY=...      # or OPENAI_API_KEY with --ai openai
.venv/bin/python -m migrateos plan    --migration demo --ai openrouter --model <model id>
.venv/bin/python -m migrateos approve --migration demo --set customfield_10032=select:Environment
export NOTION_TOKEN=...            # integration token; the parent page must be shared with it
.venv/bin/python -m migrateos people  --migration demo            # optional: match Jira users to members
.venv/bin/python -m migrateos people  --migration demo --set u-ben=<notion user id>
.venv/bin/python -m migrateos run --migration demo --parent <page id> --test 10
.venv/bin/python -m migrateos run --migration demo --parent <page id>     # rerun any time to resume
.venv/bin/python -m migrateos verify --migration demo --expect data/synth/defects.json
.venv/bin/python -m migrateos ledger --migration demo --csv ledger.csv
.venv/bin/python -m pytest -q
```

## Crash safety

Every Notion write is recorded before and after it is sent (`writes` table). After a crash or a
lost reply, the loader asks Notion whether the write landed (Jira key property, child count,
comment marker, file caption) before sending again. `tests/test_load.py` kills a run at every
one of its Notion calls, resumes, and checks one page per issue with no duplicate blocks,
comments or files.

## Keeping Notion up to date

Rerun `extract` then `run` at any time (for example the final catch-up before switching over):

- changed properties are updated in place;
- a changed description replaces the page text; attachments stay, and the new text goes above them;
- edited comments are updated; comments and attachments removed in Jira are removed from Notion;
- files above 20 MB are sent in 10 MB parts, each part recorded, so a crash resumes from that part
  (an expired upload starts again). Files above the workspace's limit, read from Notion, are reported lost.

People: without `people`, Assignee/Reporter are written as names. After `people`, exact email
matches become Notion members; name-only matches are suggestions until confirmed with `--set`.
Every name is also kept as text in "<property> (Jira)", so unmatched people are never dropped.
Needs the integration's "read user information including email addresses" capability. Guests are not
listed by Notion's API, so they stay as text.

## Verification and the Loss Ledger

`verify` only reads from Notion. It checks every source item (page, property, relation, body,
comment, file, plus project history) against the Jira snapshot, not against what was sent, and
gives it one status: preserved, changed, lost, or unverified. A failed read is never "lost".
Each entry records severity and whether an approved rule predicted it; unexpected entries are
flagged for review. Totals per item type must equal the source counts, or the report cannot be
signed.

Page bodies get two independent checks: every Jira word must appear in Notion in order (read
from the original ADF, so converter bugs are caught), and the block structure read back must
equal what the approved conversion produced. Files are compared by content fingerprint.

`tests/test_verify.py` checks the ledger against the planted-defect answer key, then damages
Notion after loading (deleted block, changed number, deleted comment, corrupt file, missing or
duplicate page, wrong relation, failed read, unsupported block) and checks each is caught.

## Sign-off

`report.py`: decisions on findings (accepted, repair planned, repaired, manual task) sit next to the facts and
survive re-verifying. A report can be signed only when verify is current, totals add up, every flagged finding has
a decision and no critical finding is waiting for repair. The signed report stores the ledger fingerprint and shows
as out of date if the ledger changes.

## How AI is used

Code decides everything deterministic. Only fields whose meaning is unclear reach the
agent, as pre-processed field cards. An answer that fails its code check is asked again
alone, with more detail and the exact errors; after that a safe default is used and the
item is flagged for a person. Person edits are saved as examples for the next run.
See `migrateos/ai/step.py`.

Providers: `--ai openai` or `--ai openrouter` (same chat-completions format; `ai/llm.py`).
The model is always your choice (`--model` or `MIGRATEOS_MODEL`). Every call is logged in
`ai_calls` with the model that answered. Prompts include sample field values, so only send
real customer data to a provider whose data terms the customer accepts.

- A5 (`agents/field_designer.py`) suggests property types for fields whose meaning is unclear.
- A11 (`agents/meaning_checker.py`) sees only changed page text, cut down to the regions that
  differ, and suggests whether the meaning survived. It must quote both sides; code checks the
  quotes are real. It never changes a status.
