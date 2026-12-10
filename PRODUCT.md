# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

React (Vite, TypeScript) front end in `web/`; Django back end in `server/` that calls the Python engine in `engine/` directly. Runs locally on the user's machine (localhost). Chosen by the user.

## Users

Primary audience right now: Notion's Forward Deployed Engineering hiring team, evaluating the builder through a working demo (the user chose "demo for Notion hiring"). The persona the product is built for, and the one the demo plays: a migration engineer moving a company's Jira (Cloud or Data Center) into Notion, who must hand a customer lead proof that nothing was silently lost.

## Product Purpose

MigrateOS moves Jira projects into editable Notion databases and proves what happened to every item. Success: a migration that can be stopped and resumed at any point without duplicates, and a signed report whose totals add up, with every change either predicted by an approved rule or decided by a person.

## Positioning

Notion's importer moves content; MigrateOS plans, moves Jira, verifies by reading Notion back against the source, and produces a sign-off report locked to the exact ledger it covers. AI is used only where meaning is involved (field types, whether changed text kept its meaning), always checked by code, never the source of a status or a count.

## Operating Context

A step workflow per migration: connect source → scan → profile → plan review and approval → people matching (optional) → test run → full run → verify (Loss Ledger) → decisions → sign-off. Long runs (minutes to hours) that may be interrupted. Data Center end of life (28 March 2029) is the business driver.

## Capabilities and Constraints

- Sources: synthetic demo project, Jira Cloud (REST v3), Jira Data Center/Server (REST v2, wiki markup converted).
- Ledger statuses: preserved, changed, lost, could not be verified; severities critical/high/medium/low; "expected" when an approved rule predicted it.
- Secrets (Notion token, Jira credentials, AI keys) come from environment variables only; never typed into or stored by the app.
- Not live-tested against real Notion or real Jira yet; several request shapes are marked VERIFY in the engine.

## Evidence on Hand

Synthetic project generator with 11 planted defects and their expected statuses (`engine/migrateos/synth`). Test suite in `engine/tests`. No customer data, customers, testimonials or benchmarks exist; none may be invented.

## Product Principles

1. Show proof, not promises: every number on screen comes from the ledger or the engine, never from AI text.
2. Facts and decisions stay separate: statuses come from verification; people record decisions next to them.
3. Safe to stop: every long action can be interrupted and resumed, and the UI says so.
4. Flag what needs a person first; everything predicted by an approved rule stays out of the way.
