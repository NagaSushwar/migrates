# MigrateOS: Data Center Exit Design

Draft, 3 December 2026. Plain English, no code. Replaces the Migration Intelligence spec.

**Labels used:** **(starting value)** = a guess to tune on test data. **(example)** = illustration only. **(to confirm)** = not yet verified. None of these may be quoted as results.

## 1. The idea in one paragraph

Atlassian's self-hosted Confluence and Jira become read-only on 28 March 2029 ([Atlassian](https://www.atlassian.com/licensing/data-center-end-of-life)). Large companies that choose Notion need more than an import button. They need a plan for a very large wiki, a route for Jira, links that still work, permissions handled, and proof before switching off. MigrateOS is the control centre for that move. **Notion's importer moves Confluence pages; MigrateOS plans, moves Jira, reconnects, verifies and produces the exit pack.**

## 2. The company's view: who is involved

| Person | Wants | MigrateOS gives them |
|---|---|---|
| CIO or IT director | Off Data Center before the deadline, no surprises | Plan, dates, risk, final "safe to switch off" report |
| Atlassian admin | Not to overload the live servers | Gentle reading, scheduled windows |
| Security team | No data leaks, data stays in approved places | Read-only access, in-region running, permission checklist |
| Legal or compliance | Records kept as required | History archive, audit trail |
| Space owners | Their team's content arrives correctly | Their own review queue and sign-off |
| Employees | Old links still work, nothing lost | Redirect map, working links in Notion |
| Notion regional FDE | A smooth project they can stand behind | Plans and evidence to show the customer |
| India FDE (this role) | Run the technical work reliably | The engine, the tracking, the checks |

## 3. How a project runs, phase by phase

| Phase | What happens | Gate to move on |
|---|---|---|
| 1. Discovery | Connect read-only, take inventory, score risks | Inventory complete and counts reconciled |
| 2. Plan | Decide what to archive, design Jira databases, build batches and waves | Customer approves scope and plan |
| 3. Pilot | Run one representative space and one Jira project end to end | Pilot passes the verification thresholds |
| 4. Waves | Run batches wave by wave; check each one | Each wave signed by its space owners |
| 5. Cutover | Freeze, final change pass, verify, switch on redirects | Go/no-go checklist passed |
| 6. Hypercare | Fix reported issues, answer "where did my page go?" | Issue rate low enough to hand off |
| 7. Exit | Hand over history archive, evidence and runbook | Customer signs off |

**Go/no-go thresholds (starting values):** no critical item lost; every high-severity finding fixed or accepted by name; every batch reconciled; redirect map tested.

## 4. New things a large company needs

These were missing from the earlier plans.

| Addition | Why a big company needs it |
|---|---|
| **Archive candidates** | Old, unused content makes the move slower and costlier. Owners approve what to leave behind |
| **People mapping** | Atlassian users and groups must match Notion users and groups. People who left need a decision |
| **Personal spaces** | Usually large and private. Owners choose: move, export or delete |
| **Freeze per wave** | Confluence spaces go read-only while their batch moves, so nothing is edited mid-copy |
| **Redirect map** | Self-hosted Confluence sits behind the company's own web server. A generated old-address to new-address list lets IT keep old links working |
| **History archive** | Notion does not import page history. We export it to files the company keeps |
| **Workflow notes** | Jira workflows and automations do not transfer. We list them so someone can redesign them in Notion |
| **Region check** | Notion offers data residency in the US, EU, Japan and South Korea ([Notion](https://www.notion.com/help/data-residency)). India is not listed, so Indian customers must confirm their choice |
| **Owner messages** | Each space owner gets a generated note: what moves, when, and what to check |

## 5. Algorithms

Each algorithm is written as steps. Code decides; AI only suggests where noted.

### 5.1 Inventory crawl (reading Confluence and Jira safely)

**Goal:** a complete, consistent list of everything, without overloading the customer's live servers.

1. List every space (Confluence) or project (Jira) in pages of results.
2. For each, list all items, saving a checkpoint after every page of results so a crash resumes there.
3. List everything a second time. Any item in one list but not the other is fetched directly and checked. This catches items that moved during listing.
4. Fetch each item's content, version number, parent, labels, attachments and restrictions.
5. **Protect the server.** Start with a small number of parallel requests. If responses stay fast and error-free, add one. If response time rises above a limit or errors appear, halve the number. This is the method computer networks use to avoid overload.
6. If errors keep rising, pause entirely and alert a person.
7. Compare our counts with the totals the system reports. Any difference is listed, never hidden.

**Result:** a checkpointed snapshot, plus a list of anything we could not read and why.

### 5.2 Archive scoring

**Goal:** suggest what not to migrate, for owners to approve.

1. For each page, calculate: months since last edit, number of pages linking to it, number of people who edited it, and whether it is a draft or a duplicate.
2. Mark a page as an archive candidate only if **all** are true **(starting values)**: not edited for 24 months, no links from active pages, not on a legal-hold list.
3. Duplicates: pages with identical content fingerprints are grouped; the newest is kept, the rest suggested for archive.
4. Owners approve or reject in bulk. Nothing is archived without approval.

### 5.3 Link map

**Goal:** know which pages and tickets point to each other.

1. Read each page's hidden content and find every link to another page. Confluence writes these in a few known forms: a named link to a page title, a web address containing a page number, and a short link (to confirm how short links decode).
2. Find every Jira reference: Jira widgets inside pages, and ticket keys such as `PAY-12` that belong to a known Jira project.
3. Find every link from Jira tickets back to Confluence pages.
4. Store each link as "from, to, kind".
5. Links to pages that do not exist are marked "already broken" so the migration is not blamed.

### 5.4 Batch planner (the core algorithm)

**Goal:** split a very large wiki into import batches that fit Notion's limits, keep related pages together, and respect business priorities.

**Hard rules (never broken):**
- each batch stays under the page and size limits, using a safety margin of 80% of Notion's documented limits **(starting value)**
- pages from different waves never share a batch
- pages marked sensitive (for example HR) stay in their own batches

**Soft goal:** as few links as possible between different batches, because those links need repair later.

**Steps:**
1. **Make building blocks.** Start from each space's page tree. If a whole tree fits the limit, it is one block. If not, split it into its parent page plus each child's subtree, and repeat until every block fits.
2. **Build a map** where each block is a dot with a size, and each connection between blocks is weighted by how many links run between them.
3. **Join the most connected blocks first.** Go through the connections from strongest to weakest. Join two groups whenever the combined group stays within the limits and the hard rules.
4. **Pack the groups into batches**, largest first, each into the first batch with room.
5. **Improve.** Try moving single blocks between batches. Keep any move that reduces the links cut and breaks no rule. Stop when no move helps or after a fixed number of rounds.
6. **Make results repeatable.** Ties are always broken by page ID, so the same input gives the same plan.
7. **Output:** for each batch, a file of page IDs for Notion's importer (which accepts a CSV of page IDs), its size, its order, and the list of links that will cross batches.

**Where AI helps:** it suggests which spaces belong in the same wave by reading titles and summaries. A person approves; the approved waves become hard rules.

### 5.5 Batch tracking and retry

**Goal:** after each import, know exactly what arrived.

1. Read the batch's pages in Notion.
2. Match each source page to its Notion page (5.6).
3. Pages not found after a complete read go into a **retry file** for the importer.
4. Pages found twice (for example after a retry overlapped) go into a **duplicate report**. Nothing is deleted automatically.
5. A batch is "done" only when every page is matched, retried or accepted as missing by name.

### 5.6 Page matching at scale

**Goal:** pair source and Notion pages when the importer may not keep original IDs (to confirm).

1. **Exact:** same title under the same matched parent.
2. **Unique title:** only one candidate on each side.
3. **Content:** for remaining pages, make a compact fingerprint of each page's text. A shortcut groups pages with similar fingerprints, so we compare only likely pairs instead of every page with every other. This keeps very large wikis fast.
4. Accept a content match when similarity is at least 0.85 and clearly ahead of the next candidate **(starting values)**.
5. Ambiguous cases go to a person. One Notion page can match only one source page.

### 5.7 Jira engine

**Goal:** turn Jira into editable Notion databases, safely.

1. **Plan the databases.** Create a Projects database and a Work items database. Map each Jira field to a Notion property:

| Jira field | Notion property |
|---|---|
| Summary | Title |
| Key, ID | Text (ID is our recovery key) |
| Type, Status, Priority | Select |
| Labels, Components, Versions | Multi-select |
| Assignee, Reporter | Person, with a text copy of the name if no match |
| Created, Updated, Resolved, Due | Date |
| Story points | Number |
| Parent, Epic, Issue links | Relations within the database |
| Description | Page content |
| Comments | Notion comments, with the original author and time written in the text |
| Attachments | Files on the page |

2. **Pass 1, create rows.** Create one row per ticket in a fixed order, using the safe write method (5.8).
3. **Pass 2, connect rows.** Set parent, epic and link relations once all rows exist. Setting a relation replaces its whole value, so repeating it gives the same result.
4. **Pass 3, content.** Add the description, comments and files.
5. **Catch-up passes.** Ask Jira for tickets changed since the last pass, going back a few extra minutes to cover clock differences. Compare full ID lists to find deleted tickets; deletions are flagged, never applied automatically.
6. **Not migrated, listed instead:** workflows, automations, boards, saved filters, dashboards, permission schemes, full change history (exported to the history archive).

### 5.8 Safe write method (no duplicates)

**Goal:** a crash or timeout never creates a duplicate.

1. Before each write, record the intent, including the ticket ID.
2. Send the write.
3. Record the result.
4. **After a crash**, an intent without a result is "unknown". Look it up in Notion by its recovery key (the Jira ID property).
   - Found once: adopt it.
   - Not found after repeated checks: send again.
   - Found more than once: stop and report for a person.
5. If Notion returns a timeout error for a write, follow its documented guidance to read the object again rather than repeat the write ([Notion](https://developers.notion.com/reference/request-limits)).
6. One worker per item at a time.

### 5.9 Speed control

1. All workers share one request budget per Notion connection: 600 a minute on Business and Enterprise, 180 on other plans, plus a shared workspace limit ([Notion](https://developers.notion.com/reference/request-limits)).
2. On a "too many requests" response, pause for exactly the time Notion gives, then continue.
3. Requests are packed: up to 100 blocks per write, within the documented size limits.
4. **Time estimate:** count the requests each item needs, multiply by the number of items, divide by the measured rate from the pilot. Show a range, not one number.

### 5.10 Relinker

**Goal:** links in Notion point to Notion, not to the old systems.

1. Read migrated pages and find links to old Confluence pages or Jira tickets.
2. Look up each target in the ID map built by matching (5.6) and the Jira engine (5.7).
3. For normal text links, change only the address, keeping the words.
4. For preview blocks that cannot be edited in place, add a working link beside them; removing the old one needs approval.
5. Links with no target in Notion are listed with a reason: archived, not migrated, or already broken.
6. Read the page again to confirm.

### 5.11 Verification and the Loss Ledger

1. Turn both sides into the same list of elements: paragraphs, headings, tables, code, links, files.
2. Compare page fingerprints first; only pages that differ get a detailed comparison. This keeps very large projects fast.
3. Give every item one status:

| Status | Meaning |
|---|---|
| Preserved | Compared and equal |
| Changed | Present but different |
| Lost | Missing after a complete, successful read |
| Could not be verified | Unreadable, unsupported, changed since reading, or not exposed |

4. Numbers, dates, addresses and code must match exactly; any difference is critical.
5. Totals for each item type must add up before a report can be signed.

### 5.12 Permission planner

**Goal:** turn many Confluence restrictions into a short, checkable Notion plan.

1. For each page, work out who can view it: the space's permissions, narrowed by restrictions on the page or the pages above it. In Confluence, view restrictions pass down to child pages and edit restrictions do not (to confirm).
2. Write each page's audience as a sorted list of groups and people, and give that list a fingerprint.
3. Pages with the same fingerprint share one access rule. Large companies often have far fewer distinct audiences than pages.
4. Map each distinct audience to a Notion group, a teamspace or page sharing.
5. Sort the checklist with the smallest audiences first, because those are usually the most sensitive.
6. Version 1 cannot confirm access in Notion through its public API, so these items stay "could not be verified" until an admin ticks them.

### 5.13 Hygiene scan

1. Look for passwords, keys and tokens using known patterns plus a randomness check.
2. Look for personal data such as ID numbers or bank details using known patterns.
3. Show findings to security before migration. They decide: remove, mask or move as-is.
4. Matches are suggestions; false alarms are expected.

### 5.14 Cutover for a wave

1. Announce the freeze to the wave's users.
2. Make the wave's Confluence spaces and Jira projects read-only.
3. Run the final catch-up pass.
4. Verify and check the go/no-go thresholds.
5. Turn on the redirects for that wave.
6. If a threshold fails, the wave stays in Confluence: unfreeze it, fix the problems, try again. Notion content is kept for the next attempt.

## 6. Where AI is used

| Task | AI does | Code or person does |
|---|---|---|
| Wave grouping | Suggests groups by meaning | Person approves; code enforces |
| Archive suggestions | Explains why a page looks unused | Rules decide candidates; owner approves |
| Unknown macros | Suggests purpose and a Notion option | Person approves |
| Changed text | Suggests whether meaning changed | Status stays "changed" |
| Many findings | Groups them by likely cause | Counts come from the database |

AI reads compact page cards and requests specific items by ID. It never sets a status, approves anything or writes to Notion. Page text is treated as data, never as instructions.

## 7. System design

| Part | Choice |
|---|---|
| Engine | Python: crawl, batch planner, Jira engine, relinker, verification |
| API and screens | Node.js with TypeScript, Fastify and React |
| Database | PostgreSQL, also used as the shared job queue for both languages |
| Raw copies | Files named by content fingerprint |
| Placement | Runs inside the customer's approved environment and region |

**Reliability rules:** every step checkpoints, every write is recorded before it is sent, every job can be repeated safely, and one item has one writer at a time.

**Security rules:** read-only source tokens, encrypted secrets, no page text in logs, sensitive data masked before AI, and an add-only audit trail.

## 8. The wow moments

1. **"Here's your exit plan."** A large wiki becomes approved batches within Notion's limits.
2. **"These pages didn't arrive; here's the retry file."**
3. **Pull the plug.** The Jira engine is killed mid-run and restarts with zero duplicates.
4. **One click across systems.** A ticket link in a migrated spec opens the editable Notion ticket.
5. **"Safe to switch off?"** The ledger, permission checklist, history archive and redirect map in one exit pack.

## 9. What version 1 builds

| Built in version 1 | Later |
|---|---|
| Crawl for Confluence Cloud and Jira Cloud | Data Center connectors (APIs are similar but untested without an instance) |
| Batch planner and page-ID files | Usage-based archive scoring |
| Batch tracking and retry files | Automated redirect deployment |
| Jira engine with safe writes and catch-up | Other sources such as Monday.com |
| Relinker, verification, Loss Ledger | Permission confirmation, if Notion exposes it |
| Permission checklist, history archive | Hygiene scan beyond basic patterns |

**Testing:** our own free Atlassian test site, planted defects to measure catch rate and false alarms, and crash tests at every write step.

## 10. Open questions

| Question | Why it matters |
|---|---|
| How does Notion's importer handle links between separate batches? | Decides how much the relinker must do |
| Does the importer keep any original page ID? | Could simplify matching |
| How many page-ID imports can run at once? | Affects the timeline |
| File size limits per Notion plan | Large Jira attachments |
| Can we reach any Data Center instance legally for testing? | Data Center support stays "untested" until then |
| How do Confluence short links decode? | Link map completeness |
| Is the role still open? | Decides how fast to share |
