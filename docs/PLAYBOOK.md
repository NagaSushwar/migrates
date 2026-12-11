# Migration playbook: Jira → Notion with MigrateOS

For the engineer running a migration. It follows the standard lifecycle: each stage says what you do, which
MigrateOS step does it, what "done" means, and what usually goes wrong.

**Division of work:**
- **The regional FDE** owns discovery, scope, architecture, stakeholder communication and final acceptance.
- **The engineer running MigrateOS** owns execution: inventory, compatibility, transformation, pilot,
  cutover, reconciliation, remediation and handoff.

---

## 0. Before you start: access and data handling

| Need | How | Least privilege |
|---|---|---|
| Jira read access | Data Center: `JIRA_PAT`. Cloud: `JIRA_EMAIL` + `JIRA_API_TOKEN`. In `.env`, never on the command line. | Browse permission on the project only. Use an account that can see restricted comments and security-level issues, or they can't even be assessed. |
| Notion write access | An internal integration (`NOTION_TOKEN`), shared with **one** target page. | Share only the target page; the integration then sees nothing else. |
| AI (optional) | `OPENAI_API_KEY` or `OPENROUTER_API_KEY` | Set the migration to **Local only** when the customer's rules forbid sending data out. The engine enforces it. |

- **Where data lives:** customer data stays in `MIGRATEOS_DATA` (SQLite plus stored files) on the approved
  machine or volume. Don't copy it anywhere else.
- **Docker:** `docker compose up --build` keeps data in a named volume, never in the image.

## 1. Inventory and sampling: **Scan**

- **What it does:** reads every issue, field, comment, attachment, change and web link once, into a frozen
  snapshot. Then it profiles each field: how often it's used, distinct values, samples.
- **Done when:**
  - the issue count matches Jira's count for the project
  - hidden issues and missing numbers are reviewed (the Scan page lists them)
- **Watch for:**
  - **an anonymous scan sees only public content.** Pre-flight says so.
  - Jira-calculated fields (e.g. "Development", "Days since reply") change on every read. They're kept out
    of change detection, so a rescan doesn't show everything as changed.
- **Rescans** re-read only issues whose content changed. Use them for the delta before cutover.

## 2. Scope and pruning: **Plan**, "What to bring over"

- **Fields:** rules decide each field from its Jira type. Never-used fields are dropped. AI only suggests a
  type for unclear free-text fields, and every answer is checked against the real values. A person approves
  the plan, which is saved as a numbered version with a hash.
- **Options to settle with the regional FDE:**
  - comments and attachments
  - web links
  - **change history**
  - **Jira's own values** (Rank, votes, script fields, kept as frozen text)

## 3. Compatibility and degradation assessment: **Check (pre-flight)**

- **What it does:** runs the write rules against the snapshot **without writing anything**, and lists every
  consequence. For each risk there are options and a recommendation; a named person decides.
- **Done when:** every finding marked "needs a decision" is decided, and the pre-flight is approved.

**Findings to escalate, not absorb:**

| Finding | Typical decision |
|---|---|
| Possible credentials in the text (AWS keys, connection strings…) | Remove all flagged values. The AI only judges the unsure ones, from masked excerpts, never seeing the value. |
| Restricted comments or security-level issues | Move them to the locked Restricted page. An admin must lock it in Notion by hand; the API can't. |
| Files above the workspace limit | Send in parts, or upgrade the plan first. |
| Free workspace block limit | Upgrade before the run. A Free workspace with two or more members holds 1,000 blocks in its lifetime. |
| Issues hidden from the scan account | Rescan with a fuller account, or accept that links to them stay as text. |

Pre-flight goes stale when the snapshot, plan, people, data policy or workspace limit changes. The full run
refuses to start until it's checked and approved again.

## 4. Pilot (dry run): **Write → Test run**

- **What to do:** write the first 10–25 issues, open them in Notion with the customer, and run **Verify**.
- **Done when:** the pilot ledger has no unexpected findings, and the customer accepts how pages look
  (UAT on the pilot).

## 5. Cutover: **Write → Full run**

1. Agree a freeze window. Set the Jira project to read-only if the customer can.
2. **Scan** again to pick up changes since the pilot, then check pre-flight again and approve it.
3. **Full run**, 3 issues at a time.
   - **Live numbers to watch:** items written, requests per minute, median reply time, rate-limited and
     retried requests, refused and held items.
   - Stopping is safe at any point: every write is recorded before it's sent, so the next run resumes, and
     after a lost reply it checks Notion before resending.
4. Restricted content waits for the lock: lock the Restricted page, confirm it in Check, then run again.

## 6. Reconciliation: **Verify**

- **What it does:** reads everything back from Notion and compares it with the snapshot:
  - words, in order, from the Jira original
  - block structure
  - numbers and dates
  - every file by sha256 (zips opened, split parts checked byte for byte)
  - comments, links and history
- **The proof:** for every item type, *preserved + changed + lost + could not verify = items in Jira*. A row
  that doesn't add up means something was skipped.

## 7. Remediation

- **Notion refused items:** read the reasons on the Write page, fix the cause, then **Retry refused items**.
  Content fixed under a new rule is resent automatically on the next run.
- **Unexpected ledger findings:** fix and rerun, or have the accountable person decide, with a note.
  Expected findings (known Notion limits) can be accepted in bulk by severity.

## 8. Sign-off and handoff: **Sign off → Publish record**

1. The report can be signed only when every check passes. It carries the ledger's fingerprint, so any later
   change marks it out of date.
2. **Publish record** writes a "Migration record" page next to the migrated database, for the customer's
   team. It contains:
   - scope
   - pre-flight findings and decisions (who, when)
   - the restricted-content status
   - run figures
   - the reconciliation table
   - sign-off
   - a runbook
3. **Hypercare:** later Jira changes are synced by Scan → Check → Run → Verify. Nothing is duplicated, and
   changed text, comments and files are updated in place.

---

## Common failures and fixes (seen on real data)

| Symptom | Cause | Fix |
|---|---|---|
| `validation_error … extension that is not supported` | Notion refuses that file type | Automatic: `.txt` or `.zip`, content unchanged |
| `body failed validation` on page text | a fourth level of nesting, a table sent without its rows, or a paragraph over 100 formatting runs | Automatic: deeper levels and tables follow in later requests; paragraph split |
| `403 restricted_resource`, `block_limit` | Free workspace block limit | Upgrade the workspace, then run again (it resumes) |
| A run "stuck" on one number | an issue with dozens of comments | Progress counts every item; watch the live numbers |
| `The read operation timed out` | network | Run again: uncertain writes are checked before resending |
| Scan stops with "could not find the site" mid-way | DNS or network blip | Fixed: retries for about 4 minutes once the site has answered |
| Ledger: dates "changed" | Notion keeps minutes | Expected: the exact time is in "Exact times (Jira)" |

## Reference numbers (TOOLS)

- **Volume:** 3,572 issues, 8,214 comments, 295 attachments (566 MB), 292 Jira fields (90 used).
- **Duration:** about 17 hours writing one issue at a time.
- **First pass:** 25 files and 3 page texts refused by Notion. All were fixed by rules and resent
  automatically, with 0 refusals left.
