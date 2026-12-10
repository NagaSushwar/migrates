# Migration Intelligence: Product and Engineering Spec

Version 1 draft, 24 November 2026. Plain English, no code.

Numbers marked **(starting value)** are guesses to be tuned on test data. Numbers marked **(target)** are goals, not results. Neither may be quoted as a result.

---

## 1. Summary

Migration Intelligence checks a Confluence to Notion import item by item, records what survived, and repairs approved damage. **Notion's own importer still moves the data.**

- **Who uses it:** a migration engineer, plus an approver who signs off.
- **Main output:** the **Loss Ledger**. Every page, table, file and link gets one status: preserved, changed, lost, or could not be verified.
- **Proof:** a benchmark that plants known defects and measures how many we catch and how many alarms are false.

**Why it is needed.** Notion's [import guide](https://www.notion.com/help/import-from-confluence) says:

- permissions and history do not import
- most macros are unsupported
- complex tables may degrade
- hierarchy sometimes is not fully preserved
- temporary Confluence API failures can make individual pages fail

**What success means:**

1. Every source item has exactly one status.
2. Nothing is called "preserved" unless it was actually compared.
3. Every repair is approved first and checked again afterwards.
4. A crash during repair never creates a duplicate.

---

## 2. Words used in this document

| Word | Meaning |
|---|---|
| Source | The Confluence site we read from |
| Destination | The Notion workspace the importer wrote to |
| Space | A team's section in Confluence |
| Storage format | The hidden code Confluence keeps behind a page |
| Macro | A special Confluence widget, such as an info box or a Jira list |
| Block | One piece of a Notion page: a paragraph, heading, table and so on |
| Snapshot | A saved copy of one side at one moment, never edited |
| Element | One thing we compare: a paragraph, table, link, file |
| Finding | One ledger entry that is not "preserved" |
| Fingerprint | A short code calculated from content; the same content gives the same code |
| Idempotent | Safe to run twice; the second run changes nothing |

---

## 3. Scope and decisions

| Area | In version 1 | Not in version 1 |
|---|---|---|
| Source | Confluence Cloud pages, attachments, links, macros, comment counts | Data Center, Jira, Google Drive, whiteboards |
| Moving data | Notion's importer, run by the engineer | Our own bulk importer |
| Checking | Full comparison of every in-scope page | Monitoring after sign-off |
| Repair | Six automatic types, plus re-import lists and manual tasks | Deleting Notion content |
| Permissions | A checklist from source restrictions | Automatic verification |
| Restructuring | Suggestions only | Building databases |

| Decision | Reason |
|---|---|
| Work beside the importer | Copying is already solved |
| Read Notion blocks, not Markdown | Notion's [Markdown output](https://developers.notion.com/reference/retrieve-page-markdown) does not support some blocks, such as bookmarks and embeds |
| Permissions are "could not be verified" | I found no endpoint listing who can see a page in Notion's [API index](https://developers.notion.com/llms.txt) |
| PostgreSQL also runs the job queue | One database to operate; work and status save together |
| Code decides status, not AI | Results must be repeatable |
| Test data only | The job post forbids customer data in unmanaged systems. Never use your employer's data |

---

## 4. The process, start to finish

```
 1 Connect ─► 2 Snapshot source ─► 3 Risk scan ─► 4 Approve expectations
                                                          │
                                                          ▼
 8 Compare ◄─ 7 Match pages ◄─ 6 Snapshot Notion ◄─ 5 Import (Notion's importer)
     │                              ▲
     ▼                              │ check again
 9 Review ──► fix needed? ── yes ─► 10 Repair
                  │
                  no
                  ▼
            11 Sign-off and evidence report
```

| # | Step | What happens | Who | Done when |
|---|---|---|---|---|
| 1 | Connect | Enter the Confluence site and spaces, and the Notion root page. Test both | Engineer | Both tests pass |
| 2 | Snapshot source | Read every page, attachment and link; save as received | System | Count reconciled; unreadable items listed |
| 3 | Risk scan | List macros, complex tables and other known risks | System | Report ready |
| 4 | Approve expectations | Agree which losses are acceptable | Approver | Approved and versioned |
| 5 | Import | Run Notion's importer; record method, time and root page | Engineer | Marked complete |
| 6 | Snapshot Notion | Read every page under the root | System | Every reachable page read |
| 7 | Match pages | Pair each source page with its Notion page | System, engineer for unclear cases | All pages matched, missing or ambiguous |
| 8 | Compare | Compare each pair and fill the ledger | System | Every element has one status |
| 9 | Review | Accept, fix or assign each finding | Engineer | No undecided high-severity finding |
| 10 | Repair | Plan, approve, write, then return to step 6 for the touched pages | Engineer, approver | Repairs re-checked |
| 11 | Sign-off | Freeze the ledger and export evidence | Approver | Report signed |

**If Confluence changes during the project:** we compare page version numbers after the import. A page edited since our snapshot is marked **drifted** and cannot be verified until it is read again.

**If a step fails:** it stops at the failed item, keeps finished work, and offers "resume".

---

## 5. Risk scan

Each risk comes from a versioned rule with a name, how to detect it, why it matters, severity, and a source link.

| Risk | How it is detected | Expected result in Notion |
|---|---|---|
| Unsupported macro | Macro name not on the supported list | Flattened or missing |
| Merged cells or a table in a table | Row or column spans; nested table | May fail or degrade |
| Block LaTeX | LaTeX block macro | Imports incorrectly |
| Gliffy diagram | Gliffy macro | Not supported by the file importer |
| Unused attachment | File not referenced on its page | Not imported |
| Restricted page | Source restrictions found | Access must be set again |
| Private page the token cannot read | Counted only if Confluence reveals it | Not imported |
| Link to a missing page | Target not in the source | Already broken before import |
| Very large space | Pages or bytes near importer limits | May fail; split it |

The documented limits are about **50,000 pages or 30 GB per import**, and **5 GB for ZIP** (15 GB on request).

---

## 6. Matching pages

The importer is not documented to keep Confluence page IDs, so we match in order:

1. **Exact:** same title and same matched parent.
2. **Unique title:** only one page on each side has that title.
3. **Content:** text similarity of at least 0.85 and a clear lead of 0.10 over the next candidate **(starting values)**.
4. **Otherwise:** ambiguous candidates go to a person; with no candidate, the page is missing.

One Notion page can match only one source page. Every match stores its method, score and who confirmed it. Pages found only in Notion are listed as **added**, separately from the ledger.

---

## 7. The Loss Ledger

### 7.1 Statuses

| Status | Exact meaning |
|---|---|
| Preserved | Compared, and equal under the rules below |
| Changed | Present, but different |
| Lost | Expected in Notion and absent, after a complete successful read |
| Could not be verified | Unreadable, unsupported, drifted, ambiguous, or not exposed by the API |

**Failed reads are never "lost".** They are "could not be verified".

Each entry also has:

- **Severity:** critical, high, medium or low
- **Expected:** whether an approved rule predicted it
- **Resolution:** open, accepted, repair planned, repaired, or manual task
- **Evidence:** source value, destination value, rule version, snapshot IDs

Status describes facts. Resolution describes what people decided. They never overwrite each other.

### 7.2 What is compared

| Item | Preserved when | Changed when | Severity if not preserved |
|---|---|---|---|
| Page | A match exists | Not applicable | Critical if lost |
| Title | Equal after normalizing | Different text | Medium |
| Parent | Matched to the same parent | Different parent | High |
| Text | All source words present, same order | Some words missing, moved or different | By amount missing |
| Critical values | Numbers, dates and web addresses exactly equal | Any difference | Critical |
| Heading | Same text and level; levels past Notion's range map to its deepest | Level differs | Low |
| List or task | Same items, nesting and tick state | Any differs | Medium |
| Table | Same rows, columns and cell text | Shape or a cell differs | High |
| Code | Exactly equal, including spaces | Any difference | High |
| Internal link | Points to the matched Notion page | Points elsewhere, including old Confluence | High |
| External link | Same address | Different address | Medium |
| Attachment | Same name and fingerprint, when downloadable | Content differs | High |
| Macro | Meets its approved rule | Present in another form | From its rule |
| Comments | Count equal, API import only | Count differs | Medium |
| History | Never; documented as not imported | Not applicable | Expected loss |
| Permissions | Never in version 1 | Not applicable | Critical, manual check |

### 7.3 Normalizing before comparing

- **Ignored:** repeated spaces, curly versus straight quotes, equivalent Unicode forms, colours and fonts.
- **Never ignored:** words, numbers, dates, addresses, code, order.

### 7.4 Comparing a page

1. Turn both sides into one shared list of elements.
2. Calculate a fingerprint for each element, then for the whole page.
3. If page fingerprints match, the **compared content** is preserved. Parent, files and link targets are still checked separately.
4. Otherwise line up the two lists and find equal, moved, changed and missing elements.
5. Any Notion block of type "unsupported" becomes "could not be verified". Notion [names its type but not its content](https://developers.notion.com/reference/block).

### 7.5 Totals must add up

For each item type: preserved + changed + lost + could not be verified = total source items. If not, the report cannot be signed.

---

## 8. Repair engine

### 8.1 What it can do

| Type | Action | Automatic? |
|---|---|---|
| Re-import list | CSV of missing page IDs for Notion's importer, which accepts one URL or ID per row | Person runs it |
| Missing content | Add the missing blocks at the right place | After approval |
| Broken table | Add a rebuilt copy beside the damaged one; a person removes the old one | After approval |
| Missing file | Upload and attach it | After approval |
| Wrong link | Point it to the matched Notion page | After approval |
| Wrong parent | [Move the page](https://developers.notion.com/reference/move-page) | After approval |
| Wrong title | Correct it | After approval |
| Permissions, unusual macros | Task with instructions | Person |

### 8.2 Safety rules

1. **No deletion.** Ever, in version 1.
2. **Preview:** the approver sees before and after, plus the number of requests.
3. **No surprises:** if the Notion page was edited since our snapshot, stop and ask for a new snapshot.
4. **One writer per page** at a time.
5. **Plans are frozen on approval.** A changed plan needs new approval.
6. **Check again:** only a fresh read can mark a finding repaired.

### 8.3 Surviving a crash

I found no documented idempotency key in the Notion pages I read, so we use our own record:

1. Save the **intent** and the page's current block IDs.
2. Send one request.
3. Save the result and new IDs.

After a crash, an intent without a result is **unknown**, so it is never simply resent:

- Read the page again and look for new blocks matching the planned content.
- **One clear match:** adopt it.
- **No match after repeated reads:** send again.
- **More than one match, or signs of human editing:** stop and ask a person.

A write can save and still return 503. Notion's [guide](https://developers.notion.com/reference/request-limits) says to read the object again, and supplies `committed_resource_id` for new pages. We follow that.

**Remaining risk:** if a person adds identical content at the same moment, we cannot tell who wrote it. The approver is asked to keep the page unedited during repair.

### 8.4 Repair states

`draft → approved → running → checking → repaired`, with side exits `needs a person`, `failed` and `cancelled`.

---

## 9. Where AI is used

| Task | AI does | Code or person does |
|---|---|---|
| Unknown macro | Suggests its purpose and a Notion option | Person approves |
| Changed text | Suggests whether meaning changed, quoting both sides | Status stays "changed"; person decides |
| Many findings | Groups them and explains likely causes | Counts come from the database |

**Preparing the input (your "story map" idea):** code builds a page card with title, location, outline, facts and element IDs. The AI reads the card, then may request specific elements by ID. It never receives a whole space.

**Controls:**

- answers must follow a fixed format and cite element IDs; invented IDs are rejected
- AI cannot set a status, approve anything or write to Notion
- page text is treated as data, so instructions hidden in pages are ignored
- secrets and personal data are masked by best effort, and AI is off by default per project
- answers are stored with model and prompt version; each project has a spending limit
- if AI is unavailable, checking and repair still work

---

## 10. Architecture

```
   Browser (React)
        │
        ▼
   API (Node.js) ───────► PostgreSQL ◄─────── Worker (Node.js)
   login, requests,        state, ledger,      snapshots, compare,
   approvals               job queue           repairs, AI
                                                  │
              ┌──────────────┬────────────────────┼──────────────┐
              ▼              ▼                    ▼              ▼
         File store     Confluence             Notion         AI model
         raw copies     read only         read, approved      masked text,
                                              writes            optional
```

Only the worker contacts Confluence, Notion and the AI model.

| Part | Choice | Why |
|---|---|---|
| Language | TypeScript on Node.js | Your choice; the job lists Node.js or TypeScript |
| API | Fastify | Small, fast, checks input formats |
| Frontend | React with Vite | Simple; no server rendering needed |
| Database | PostgreSQL with hand-written SQL migrations | Shows real SQL and data modeling |
| Jobs | pg-boss | Queue inside PostgreSQL, so no Redis |
| Input checks | Zod | One definition shared by both sides |
| File store | Local folder, named by fingerprint | Replaceable by cloud storage |
| Tests | Vitest, Playwright | Logic and browser |

Versions are pinned when the project is created. Node 26.13 is installed on this Mac. **Docker and PostgreSQL are not**, so one is needed.

### Folders

| Folder | Holds |
|---|---|
| apps/api | API server |
| apps/worker | Background jobs |
| apps/web | Frontend |
| packages/core | Shared element format, matching, comparison, ledger rules. No network or database |
| packages/connectors | Confluence and Notion clients |
| packages/db | Migrations and queries |
| tools/fake-servers | Pretend Confluence and Notion for tests |
| benchmark | Planted-defect benchmark |

Keeping `core` free of network and database makes it fast and fully testable.

---

## 11. Backend details

### 11.1 Modules

| Module | Job |
|---|---|
| Projects | Create projects and enforce the step order |
| Connections | Store encrypted tokens and test access |
| Source reader | Snapshot Confluence |
| Destination reader | Snapshot Notion |
| Normalizer | Turn both sides into shared elements |
| Risk scanner | Run risk rules |
| Matcher | Pair pages |
| Comparer | Produce ledger entries |
| Repair planner | Build plans and previews |
| Repair runner | Execute and recover |
| AI gateway | Mask, limit, record, validate |
| Reporter | Build evidence reports |
| Audit | Record who did what |

### 11.2 Reading Confluence

- Uses [REST API v2](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/) with storage format, following cursors to the end.
- De-duplicates by ID and lists twice. If the two lists differ, it lists again and reports the difference.
- Saves page version, parent, title, body, labels, attachments and link targets.
- Uses a read-only approach: the client has no write functions.
- Slows down on 429 and follows the wait time Confluence gives.

### 11.3 Reading Notion

- Starts at the root page and walks all children, page by page.
- Limits per connection are **600 requests a minute on Business and Enterprise, 180 on other plans**, plus a shared workspace limit ([source](https://developers.notion.com/reference/request-limits)).
- A single rate controller is shared by all workers and obeys `Retry-After`.
- A 403 or 404 is recorded as unreadable, not lost.
- A snapshot is **complete** only if every discovered page was fully read. Otherwise affected items cannot be "lost".

### 11.4 Writing to Notion

Each request respects the documented limits: 100 blocks per append, two levels of nesting, 2,000 characters per text piece, 1,000 blocks and 500 KB overall. Files above 20 MB use multi-part upload.

Retry rules:

| Response | Action |
|---|---|
| 429 or 529 | Wait, then retry, up to a limit |
| `public_api_request_blocked` | Stop; a person must contact Notion |
| 500, 502, 504 on a write | Treat as unknown; follow section 8.3 |
| 503 on a write | Follow its retry guidance, then section 8.3 |
| 400 | Stop; our request is wrong |
| 401 or 403 | Stop; access or plan problem |

### 11.5 Jobs

| Job | Safe to repeat because |
|---|---|
| Snapshot page | Saved by snapshot, page and version |
| Compare page | Output depends only on snapshots and rule version |
| Repair operation | Intent record, section 8.3 |
| Build report | Reads a frozen ledger |

A failing job retries five times with growing waits **(starting value)**, then goes to a "failed jobs" list. Other pages continue.

### 11.6 Data model

| Table | Main contents |
|---|---|
| users | Name, email, password hash, role |
| projects | Name, status, owner, settings |
| connections | Project, type, encrypted token, last test |
| snapshots | Side, start, finish, complete or not |
| pages | Snapshot, outside ID, parent, title, version, page fingerprint, raw file |
| elements | Page, type, position, parent element, content, fingerprint |
| attachments | Page, name, size, fingerprint, referenced or not |
| links | From page, target, kind |
| rules | Rule name, version, contents, source |
| expectations | Project, rule version, accepted, approver |
| matches | Source page, Notion page, method, score, confirmer |
| ledger_entries | Comparison, source item, status, severity, expected, evidence |
| resolutions | Ledger entry, decision, person, time, note |
| repair_plans | Project, state, content fingerprint, approver |
| repair_operations | Plan, type, target, intent, before IDs, result, state |
| ai_calls | Purpose, model, prompt version, cost, result |
| audit_events | Person, action, target, time. Add only |
| reports | Ledger version, file, signer, time |

Rules enforced by the database:

- one ledger entry per source item per comparison
- one Notion page per match set
- an operation cannot run without an approved plan
- audit events cannot be edited by the application's database account

### 11.7 API

| Area | What it offers |
|---|---|
| Sign-in | Sign in, sign out, current user |
| Projects | Create, list, view, update |
| Connections | Save, test, remove |
| Snapshots | Start, progress, list problems |
| Risks | List, filter, approve expectations |
| Import | Record method, root page and completion |
| Matches | List, confirm, change, mark missing |
| Comparisons | Start, progress, totals |
| Ledger | Filter, view one entry, record a resolution |
| Repairs | Create plan, preview, approve, run, pause, resume, cancel |
| Reports | Build, download, sign |
| Audit | Search |
| Health | Server, database, queue status |

Rules for all of them: input is checked, lists are paged, errors use one format with a request ID, every project request checks access, long work returns a job ID, and repeated clicks do not start duplicate jobs.

---

## 12. Frontend screens

| Screen | Shows | Main actions |
|---|---|---|
| Sign in | Email and password | Sign in |
| Projects | Name, step, open findings, last activity | New project, open |
| New project | Connections, spaces, Notion root | Test, save |
| Overview | 11-step progress, totals, next action | Continue, resume failed step |
| Risk scan | Risks by severity, affected pages | Filter, approve expectations |
| Import guide | Suggested steps and record form | Mark complete |
| Matching | Unclear pages, candidates side by side | Confirm, choose, mark missing |
| Ledger | All items with filters and totals | Open, assign, accept in bulk |
| Finding | Confluence left, Notion right, differences highlighted, rule and evidence | Accept, plan repair, make task |
| Repair plan | Before and after, request count, warnings | Approve, reject |
| Repair run | Live progress, unknown operations | Pause, resume, decide |
| Evidence report | Totals, exceptions, approvals, method | Sign, download |
| Audit | Who did what | Search |
| Settings | Users, AI, limits | Save |

**Every screen has** loading, empty, error and partial-data states, says when data was last read, works by keyboard, and never uses colour alone.

**Confluence content is untrusted.** It is shown as cleaned text, never run as page code.

| Role | Can do |
|---|---|
| Engineer | Everything except approve and sign |
| Approver | Approve expectations and repairs, sign reports |
| Viewer | Read only |

In the demo you may hold two accounts. The report says so honestly.

---

## 13. Security, reliability, monitoring

| Area | Requirement |
|---|---|
| Tokens | Encrypted at rest, key outside the database, never shown or logged |
| Access | Confluence read only; Notion limited to the import root where possible |
| Sessions | Secure cookies, protection against forged requests, sign-in limits |
| File downloads | Only from approved hosts, with size limits |
| Data removal | Delete project removes content; a small audit record remains |
| Logs | IDs and counts, never page text or tokens |
| Recovery | Any process can stop at any time and continue |
| Monitoring | Requests, 429s, errors, queue length, pages per minute, unknown operations |
| Trace | One ID follows a page from snapshot to repair |

Version 1 runs on one computer with test data. It is **not** certified for customer data.

---

## 14. Testing and benchmark

### 14.1 Tests

| Kind | What it proves |
|---|---|
| Unit | Every comparison rule |
| Golden files | Saved Confluence pages produce the expected elements |
| Property | Comparing a page with itself is always preserved |
| Connector | Paging, limits and errors, using fake servers |
| Crash | Worker stopped before sending, after sending, and after saving: no loss or duplicates |
| Browser | The whole process |
| Live | A small run against real Confluence and Notion test accounts |

### 14.2 Benchmark

1. Create about 200 varied test pages **(starting value)** in our own Confluence site.
2. Import them with Notion's importer and take a Notion snapshot.
3. Run the checker on it: result A, which includes real importer problems.
4. Plant known defects in copies of the snapshot, and a smaller set in real Notion.
5. Run again: result B. Findings new in B are compared with the planted list.
6. A person labels a random sample of A to measure false alarms on real imports.
7. Rules are tuned on one set and measured on a **separate held-out set**.

Defect types: missing page, missing paragraph, changed number, wrong parent, lost table row, changed cell, broken link, missing file, altered code, reordered steps.

| Measure | Target |
|---|---|
| Planted lost or changed items caught | At least 95% **(target)** |
| Findings that are false alarms | At most 5% **(target)** |
| Repairs confirmed on re-check | At least 95% **(target)** |
| Duplicates after crash tests | 0 **(target)** |

Report the real results even if they miss the target, including results per defect type and sample sizes.

---

## 15. Build plan

About 19 full working days, longer if done in evenings. **Share after M3**, when the first real number exists.

| Milestone | Days | Result | Accepted when |
|---|---|---|---|
| M0 Setup | 1 | Project, database, sign-in, test accounts | Starts with one command |
| M1 Snapshots | 3 | Read both sides | Counts reconcile; stop and resume works |
| M2 Compare | 4 | Matching and ledger | Totals always add up |
| M3 Benchmark | 2 | First measured result | Held-out results produced |
| M4 Screens | 3 | Frontend for steps 1 to 9 | Full flow works in a browser |
| M5 Repair | 4 | Plans, approvals, recovery | Crash tests pass |
| M6 Finish | 2 | Report, runbook, README, video | Someone else can follow it |

If time is short, cut in this order: AI, broken-table repair, title repair, audit screen. **Never cut the benchmark or crash tests.**

After each milestone you explain the work back in your own words. If you cannot, we stop and go over it.

---

## 16. Fit with the job post

| Job post | This project |
|---|---|
| Validation and reconciliation evidence | Ledger, totals, signed report |
| Compatibility and degradation assessment | Risk scan |
| Idempotency, recovery, safe reruns | Repair engine, crash tests |
| SQL and data modeling | Section 11.6 |
| REST APIs and rate limits | Both connectors |
| Node.js or TypeScript | Whole product |
| AI and evaluation | Section 9, benchmark |
| Auditable records, runbook | Audit, report, M6 |

**Gaps this project does not close:**

- **Python.** The post asks for "strong hands-on Python", and Node.js is listed separately. Suggestion: write the benchmark in Python. It also makes it an independent check.
- **Production experience.** The post wants production systems, "not only prototypes". This must come from your work history.
- **3 to 6 years of experience.**

---

## 17. Open questions

| Question | Why it matters | When |
|---|---|---|
| Can your Notion plan run the Confluence importer? | Everything depends on it | Before M0 |
| What does the importer really keep, and does it leave source IDs? | May make matching easier | M1 |
| Does Confluence Free allow page restrictions? Search results say no | Permission checklist may need a Standard trial | M1 |
| Can attachments be downloaded from both sides? | Otherwise they cannot be fully verified | M1 |
| Does the [Free block limit](https://developers.notion.com/reference/workspace-block-limits) affect us? Single-member Free workspaces are unlimited | Could stop test repairs | M0 |
| Docker or PostgreSQL? | Neither is installed | M0 |
| Benchmark in Python? | Covers the job's main language | Before M3 |
| Product name | "Migration Intelligence" is a working name | Before sharing |

---

## 18. Not claimed

- That Notion lacks internal tools like this
- That it has been used by a customer
- Any accuracy number before the benchmark has run
- Any automatic permission verification
