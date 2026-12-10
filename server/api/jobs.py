"""Background jobs: scan, plan, people, run, verify.

One job per migration at a time, in a thread. Progress is written to the engine's
`jobs` table (throttled), so the UI just polls. Stop sets a flag; the engine's
progress hook raises at the next safe point, and because every Notion write is
recorded, the next run resumes where this one stopped. On server start, jobs left
"running" by a crash are marked interrupted.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from dataclasses import asdict, is_dataclass
from typing import Any, Callable, Dict, Optional

from migrateos import preflight as pre
from migrateos.ai.llm import make_llm
from migrateos.control import page_url, publish
from migrateos.drill import wrap as wrap_drill
from migrateos.extract import run_extract
from migrateos.load import Loader, RunPaused
from migrateos.people import match_people
from migrateos.plan import build_plan
from migrateos.profile import run_profile
from migrateos.sources import open_source
from migrateos.store import canonical_json, now
from migrateos.verify import Verifier

from . import services

log = logging.getLogger("api")
KINDS = ("scan", "plan", "people", "preflight", "run", "verify", "publish")
_running: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()


class Stopped(Exception):
    """Raised inside the engine's progress hook when someone pressed Stop."""


def recover_after_restart() -> None:
    try:
        with services.store() as s:
            with s.tx() as c:
                c.execute("UPDATE jobs SET state = 'interrupted', error = 'The server stopped during this job;"
                          " run it again to resume', updated_at = ? WHERE state = 'running'", (now(),))
    except Exception:  # first start: no database yet
        log.exception("could not recover jobs")


def latest(s, mid: str) -> Optional[Dict[str, Any]]:
    row = s.one("SELECT * FROM jobs WHERE migration_id = ? ORDER BY id DESC LIMIT 1", mid)
    return job_dict(row) if row else None


def job_dict(row) -> Dict[str, Any]:
    d = dict(row)
    for k in ("result_json", "options_json", "metrics_json"):
        d[k[:-5]] = json.loads(d.pop(k)) if d.get(k) else None
    return d


def start(mid: str, kind: str, options: Dict[str, Any]) -> Dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"Unknown job '{kind}'")
    with _lock:
        if mid in _running:
            raise ValueError("Another step is still running for this migration")
        with services.store() as s:
            s.migration(mid)
            ts = now()
            with s.tx() as c:
                cur = c.execute("INSERT INTO jobs (migration_id, kind, state, progress_done, created_at, updated_at,"
                                " label, options_json) VALUES (?, ?, 'running', 0, ?, ?, 'Starting', ?)",
                                (mid, kind, ts, ts, canonical_json(options)))
                jid = cur.lastrowid
            job = job_dict(s.one("SELECT * FROM jobs WHERE id = ?", jid))
        stop = threading.Event()
        t = threading.Thread(target=_run, args=(jid, mid, kind, options, stop), daemon=True,
                             name=f"job-{kind}-{mid}")
        _running[mid] = {"thread": t, "stop": stop, "job": jid}
        t.start()
    return job


def stop(mid: str) -> bool:
    with _lock:
        r = _running.get(mid)
        if not r:
            return False
        r["stop"].set()
        return True


def _run(jid: int, mid: str, kind: str, options: Dict[str, Any], stop_flag: threading.Event) -> None:
    last = [0.0]

    def update(**fields: Any) -> None:
        fields["updated_at"] = now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        with services.store() as s:
            with s.tx() as c:
                c.execute(f"UPDATE jobs SET {cols} WHERE id = ?", (*fields.values(), jid))

    def progress(done: int, total: Optional[int], label: str) -> None:
        if stop_flag.is_set():
            raise Stopped()
        t = time.monotonic()
        if t - last[0] > 0.25 or (total and done >= total):
            last[0] = t
            update(progress_done=done, progress_total=total, label=label)

    try:
        result = RUNNERS[kind](mid, options, progress)
        update(state="done", label="Finished", result_json=canonical_json(_plain(result)))
    except Stopped:
        update(state="stopped", label="Stopped", error="Stopped by you. Run it again to continue where it stopped.")
    except RunPaused as e:
        update(state="paused", label="Needs you", error=str(e))
    except Exception as e:  # shown to the user; details go to the server log
        log.error("job %s %s failed:\n%s", kind, mid, traceback.format_exc())
        update(state="failed", label="Failed", error=str(e) or e.__class__.__name__)
    finally:
        with _lock:
            _running.pop(mid, None)


def _plain(v: Any) -> Any:
    if is_dataclass(v):
        return asdict(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


# ---- runners ---------------------------------------------------------------------------

def _scan(mid: str, options: Dict[str, Any], progress: Callable) -> Dict[str, Any]:
    with services.store() as s:
        m = s.migration(mid)
        src = open_source(m["source_kind"], m["source_ref"])
        res = run_extract(s, mid, src, services.files_root(), progress)
        progress(0, None, "Profiling fields")
        cards = run_profile(s, mid)
        return {**asdict(res), "issues": res.issues, "fields_profiled": len(cards)}


def _plan(mid: str, options: Dict[str, Any], progress: Callable) -> Dict[str, Any]:
    llm = make_llm(options.get("ai", "off"), options.get("model") or None)
    progress(0, None, "Deciding field types" + (" with AI" if llm else ""))
    with services.store() as s:
        plan = build_plan(s, mid, llm)
        return {"version": plan["version"], "review": sum(1 for e in plan["entries"] if e["needs_review"])}


def _people(mid: str, options: Dict[str, Any], progress: Callable) -> Dict[str, Any]:
    with services.store() as s:
        notion, _, simulated = services.notion_target(s.migration(mid))
        progress(0, None, "Listing Notion members")
        return asdict(match_people(s, mid, notion))


def _llm(options: Dict[str, Any]):
    """The AI chosen on screen, else the defaults from .env. The engine still refuses to send anything
    when the migration's data policy is local only."""
    d = services.ai_defaults()
    return make_llm(options.get("ai", d["provider"]), options.get("model") or d["model"] or None)


def _preflight(mid: str, options: Dict[str, Any], progress: Callable) -> Dict[str, Any]:
    with services.store() as s:
        notion, _, _ = services.notion_target(s.migration(mid))
        st = pre.build(s, mid, notion, _llm(options), services.files_root(), progress)
        f = st["report"]["findings"]
        return {"version": st["version"], "findings": len(f), "to_decide": len(st["undecided"]),
                "high": sum(1 for x in f if x["severity"] == "high")}


def _load(mid: str, options: Dict[str, Any], progress: Callable) -> Dict[str, Any]:
    limit = options.get("limit")
    workers = max(1, min(int(options.get("workers") or 3), 4))
    with services.store() as s:
        why = pre.ready_for_run(s, mid)
        if why:  # every run, pilot included, writes only what an approved pre-flight described
            raise ValueError(why)
        m = s.migration(mid)
        notion, parent, simulated = services.notion_target(m)
        if options.get("drill"):  # a failure drill a person asked for: one worker, so the cut is exact
            notion, workers = wrap_drill(notion, options["drill"]), 1
        jid = s.one("SELECT id FROM jobs WHERE migration_id = ? AND kind = 'run' AND state = 'running'"
                    " ORDER BY id DESC LIMIT 1", mid)["id"]
        holder: Dict[str, Any] = {"t": 0.0}

        def with_metrics(done: int, total: Optional[int], label: str) -> None:
            progress(done, total, label)
            if time.monotonic() - holder["t"] > 2 and "loader" in holder:
                holder["t"] = time.monotonic()
                _save_metrics(jid, holder["loader"].metrics())

        loader = Loader(s, mid, notion, services.files_root(), parent, progress=with_metrics, workers=workers)
        holder["loader"] = loader
        try:
            res = loader.run(limit=int(limit) if limit else None)
        finally:
            _save_metrics(jid, loader.metrics())
            if simulated:
                services.save_sim(mid, getattr(notion, "_notion", notion))
        return res.to_dict()


def _save_metrics(jid: int, metrics: Dict[str, Any]) -> None:
    with services.store() as s:
        with s.tx() as c:
            c.execute("UPDATE jobs SET metrics_json = ? WHERE id = ?", (canonical_json(metrics), jid))


def _publish(mid: str, options: Dict[str, Any], progress: Callable) -> Dict[str, Any]:
    with services.store() as s:
        notion, parent, simulated = services.notion_target(s.migration(mid))
        progress(0, None, "Writing the migration record to Notion")
        pid = publish(s, mid, notion, parent)
        if simulated:
            services.save_sim(mid, notion)
        return {"page_id": pid, "url": None if simulated else page_url(pid)}


def _verify(mid: str, options: Dict[str, Any], progress: Callable) -> Dict[str, Any]:
    llm = make_llm(options.get("ai", "off"), options.get("model") or None)  # the Verify screen's choice
    with services.store() as s:
        notion, _, _ = services.notion_target(s.migration(mid))
        res = Verifier(s, mid, notion, llm, progress=progress, files_root=services.files_root()).run()
        return {"totals_ok": res.totals_ok, "unexpected": len(res.unexpected), "duplicates": res.duplicates,
                "added": res.added, "entries": len(res.entries)}


RUNNERS = {"scan": _scan, "plan": _plan, "people": _people, "preflight": _preflight, "run": _load,
           "verify": _verify, "publish": _publish}
