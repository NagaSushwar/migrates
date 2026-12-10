"""Glue between the web app and the engine: the store, sources, and Notion targets.

Notion target per migration (migrations.notion_parent):
  "simulated"   an in-memory Notion saved to disk between jobs, for demos without a token
  <page id>     the real Notion API, token from NOTION_TOKEN
"""
from __future__ import annotations

import os
import pickle
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from django.conf import settings

from migrateos.notion.client import NotionClient
from migrateos.notion.fake import FakeNotion
from migrateos.store import Store

DATA: Path = settings.DATA_DIR
SIMULATED = "simulated"
_sim_lock = threading.Lock()

# Members of the simulated workspace, for the synthetic demo project. Some match the synthetic
# Jira users by email, one only by name (a suggestion a person must confirm), the rest are absent.
SIM_MEMBERS = [
    {"object": "user", "id": "sim-asha", "type": "person", "name": "Asha Rao", "person": {"email": "asha@example.com"}},
    {"object": "user", "id": "sim-ben", "type": "person", "name": "Ben Okafor", "person": {"email": "ben@example.com"}},
    {"object": "user", "id": "sim-chen", "type": "person", "name": "Chen Wei", "person": {"email": "chen@example.com"}},
    {"object": "user", "id": "sim-dana", "type": "person", "name": "Dana Levi",
     "person": {"email": "dana.levi@workspace.example.com"}},
    {"object": "user", "id": "sim-bot", "type": "bot", "name": "MigrateOS", "bot": {}},
]


@contextmanager
def store() -> Iterator[Store]:
    DATA.mkdir(parents=True, exist_ok=True)
    s = Store(DATA / "migrateos.db")
    try:
        yield s
    finally:
        s.close()


def files_root() -> Path:
    return DATA / "files"


def synth_dir(mid: str) -> Path:
    return DATA / "synth" / mid


def _sim_path(mid: str) -> Path:
    return DATA / "sim" / f"{mid}.pkl"


def load_sim(mid: str) -> FakeNotion:
    path = _sim_path(mid)
    with _sim_lock:
        if path.exists():
            with path.open("rb") as fh:
                return pickle.load(fh)  # our own file, written below
    return FakeNotion(users=SIM_MEMBERS)


def save_sim(mid: str, fake: FakeNotion) -> None:
    path = _sim_path(mid)
    path.parent.mkdir(parents=True, exist_ok=True)
    fake.log = fake.log[-1000:]
    tmp = path.with_suffix(".tmp")
    with _sim_lock:
        with tmp.open("wb") as fh:
            pickle.dump(fake, fh)
        os.replace(tmp, path)


def notion_target(m: Any) -> tuple:
    """(client, parent page id, is_simulated)."""
    parent = m["notion_parent"]
    if not parent:
        raise ValueError("Choose where in Notion to write first")
    if parent == SIMULATED:
        fake = load_sim(m["id"])
        return fake, fake.parent_page, True
    token = os.environ.get("NOTION_TOKEN")
    if not token:
        raise ValueError("NOTION_TOKEN is not set. Start the server with it in the environment, "
                         "or switch this migration to Simulated Notion.")
    return NotionClient(token), parent, False


def ai_defaults() -> dict:
    """Default AI provider and model for the Plan and Verify screens (from .env)."""
    provider = os.environ.get("MIGRATEOS_AI_PROVIDER", "off")
    return {"provider": provider if provider in ("off", "openai", "openrouter") else "off",
            "model": os.environ.get("MIGRATEOS_MODEL", "")}


def secrets_status() -> dict:
    """Which secrets are present. Never their values."""
    names = ["NOTION_TOKEN", "JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PAT", "OPENAI_API_KEY", "OPENROUTER_API_KEY"]
    return {n: bool(os.environ.get(n)) for n in names}
