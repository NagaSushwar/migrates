# Notion platform feedback from a Jira → Notion migration

Field notes from migrating a real Jira Data Center project (MongoDB's public **TOOLS** project: 3,572 issues,
8,214 comments, 295 attachments, 566 MB) into Notion through the public API (version `2026-03-11`), December 2026.
Each item says what we saw, how we confirmed it, what it costs a migration, how MigrateOS works around it, and
what would remove the workaround.

"Probed" means we tested the behaviour directly against the live API with a scratch page or upload, then
deleted it.

---

## 1. The File Upload API refuses common file types, and there's no published list

- **Seen:** 25 of 295 attachments were refused with `validation_error`:
  - **by extension:** `.log`, `.py`, `.js`, `.diff`, `.patch`, `.bson`, `.tgz`, `.out`, `.vcf`, `.ar`, `.999`,
    `.4f86f5ef`, `.md_ODATA`
  - **by content type:** `application/x-javascript`, `text/x-python-script`
- **Probed:**
  - **Accepted:** `.txt`, `.zip`, `.gz`, `.tar`, `.json`, `.md`, `.csv`, `.html`, `.xml`.
  - **Refused:** `.bin`, names without an extension, and `application/x-javascript` even on a `.txt` name.
- **Cost:** source code, logs, patches and database dumps are common Jira attachments. Without a workaround,
  they don't arrive.
- **Workaround:**
  - Text files are sent as `<name>.txt`.
  - Anything else is sent inside a deterministic `.zip` holding the original unchanged, with the original
    name in the caption.
  - If a type we believed acceptable is refused anyway, the next form is tried automatically.
  - Verify downloads each file, opening zips, and compares sha256 with the original.
- **Ask:** publish the accepted extension and content-type list. Better still, accept any extension with
  `application/octet-stream`.

## 2. A comment's author name can only be set when posting; a later change is silently ignored

- **Probed:**
  - `POST /comments` with `display_name: {type: "custom", custom: {name}}` shows the Jira author's name. ✔
  - `PATCH /comments/{id}` with a new `display_name` returns success, but the name doesn't change.
- **Cost:** comments written before we knew this had to be deleted and posted again to show their authors.
  That's two requests per comment: about 16,000 requests for TOOLS.
- **Workaround:**
  - Replace once, crash-safe: an existing copy with the right name is kept, never duplicated.
  - Edit in place when only the text changed.
- **Ask:** let `PATCH` change `display_name`, or reject it with an error instead of ignoring it.

## 3. Comments and pages can't keep their original dates or authors

- **Seen:** Notion sets `created_time` and `created_by` itself. A migrated comment from 2011 shows today's date.
- **Workaround:**
  - The original author and date are written at the start of each comment.
  - Issue dates are kept in date properties.
- **Ask:** an import mode for migrations that preserves `created_time` and `created_by` (and the author on
  comments), granted to migration tokens only.

## 4. Date properties keep minutes, not seconds

- **Seen:** a date written as `2011-09-01T03:30:25.000+0000` reads back as `…03:30:00.000+00:00`. On our first
  real verify (a 42-issue project), 117 findings were this, before we added a rule for it.
- **Workaround:**
  - The full timestamp is kept in an "Exact times (Jira)" text property.
  - Verify accepts a minute-level match only when that exact value is present.
- **Ask:** keep seconds, or document the precision.

## 5. Heading levels stop at 4

- **Probed:** `heading_4` is accepted; `heading_5` and `heading_6` are refused.
- **Cost:** Jira and Confluence have six levels. Levels 5 and 6 are shown as level 4, and the ledger records it.
- **Ask:** levels 5 and 6, or a documented maximum.

## 6. Nesting depth per request is undocumented in numbers; tables must arrive with their rows

- **Probed:** three levels in one request are accepted (list in list in list; callout → table → rows). A fourth
  is refused: `children should be not present`. A table sent without its rows is refused too. Notion's
  request-limits reference mentions "the depth of children in requests" but gives no number.
- **Cost:** deeply nested Jira lists fail with the whole batch of text they were sent in, not just the deep item.
- **Workaround:**
  - Children are sent at most two levels deep per request; deeper ones follow in later requests.
  - A table nested in a container is added in a follow-up request, with its rows, so it stays in place.
- **Ask:** state the depth limit in the reference.

## 7. 100 rich-text items per block

- **Seen:** two TOOLS descriptions had paragraphs with 150 and 219 formatting runs (alternating code and
  plain text) and were refused.
- **Workaround:** split into consecutive paragraphs at line breaks, never trimmed. Recorded in the ledger.

## 8. Relations: 100 pages per request, and each write replaces the whole list

- **From the reference:** at most 100 related pages in one request, and the array is replaced on each write.
- **Workaround:** the first 100 links become relations; every link is also listed as text in "Link details".
  The ledger records it.
- **Ask:** an append mode for relation properties.

## 9. No API to set or read page access

- **Seen:** no endpoint changes who can open a page (only a webhook reports permission changes). Jira
  restricts comments to roles or groups and issues to security levels. To respect that, restricted content
  must go under a page whose access a person sets by hand.
- **Workaround:**
  - MigrateOS creates a "Restricted" page.
  - A workspace admin locks it in Notion.
  - The admin confirms in MigrateOS, which records who and when.
  - Restricted content is held back until then.
  - Verify can't confirm the lock through the API; the record says so.
- **Ask:** permission endpoints, even if limited to admin-granted migration tokens.

## 10. No API for the plan or block usage

- **From the reference:**
  - Free workspaces have a lifetime block limit: 1,000 blocks with two or more members; 5,000 for a single
    member, for workspaces created on or after 23 Nov 2026.
  - When it's reached, writes fail with `403 restricted_resource` (`additional_data.block_limit`).
  - Usage isn't exposed to integrations.
- **Cost:** a 3,572-issue migration creates tens of thousands of blocks; it would stop near block 1,000.
- **Workaround:**
  - Pre-flight infers the Free plan from `max_file_upload_size_in_bytes` (5 MB) and estimates the blocks the
    run will create.
  - The run stops with a plain message when the limit is hit, without retrying.
- **Ask:** expose `block_usage` and `block_limit` (and the plan) under `workspace_limits` on `/users/me`.

## 11. Throughput for migrations

- **Seen:** 180 requests per minute per connection on non-Business plans.
  - The 3,572-issue run needed about 17 hours writing one issue at a time, because each reply takes about a
    second.
  - Writing 3 issues at a time under one shared pacer keeps close to the limit.
- **Ask:** a bulk import endpoint, or a temporary higher limit for migration tokens.

---

*Written while building MigrateOS. Every workaround above has an automated test that reproduces the live failure.*
