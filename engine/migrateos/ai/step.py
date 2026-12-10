"""The one way MigrateOS uses AI.

Code handles everything deterministic. Only items whose answer depends on
meaning reach an agent, and every agent call follows the same loop:

  1. Prepare  - items arrive already pre-processed (e.g. field cards), and the
                step renders each one as a compact, plain-language brief.
  2. Ask      - items are batched under a size budget and sent with rules,
                past corrections (examples) and a strict JSON answer format.
  3. Check    - code checks every answer against the facts it was given.
  4. Escalate - an item that fails is NOT re-sent unchanged. It is asked again
                alone, zoomed in: more of its detail plus the exact check
                errors. One shot failed, so the input gets better prepared.
  5. Fall back- after the last level, a deterministic safe default is used and
                the item is flagged for a person.

Every call is logged (prompt, answer, check results) so any suggestion can be
explained later. Numbers shown to people are never taken from AI text.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..store import Store, canonical_json, now
from .llm import LLM, LLMError


@dataclass
class Item:
    id: str
    data: Dict[str, Any]


@dataclass
class Outcome:
    item_id: str
    answer: Dict[str, Any]
    source: str                 # ai | ai-escalated | fallback
    level: int                  # level that produced the answer (-1 for fallback)
    needs_review: bool
    errors: List[str] = field(default_factory=list)


class AgentStep(ABC):
    name: str = "agent"
    levels: int = 2             # level 0 = batched first try, level 1 = one item, zoomed
    batch_items: int = 8
    batch_chars: int = 12_000   # rough size budget for the rendered items in one call

    @abstractmethod
    def system_prompt(self) -> str: ...

    @abstractmethod
    def render_item(self, item: Item, level: int, errors: List[str]) -> str:
        """Plain-language brief of one item. Level > 0 must add detail and the errors."""

    @abstractmethod
    def task_prompt(self, briefs: List[str], examples: List[str]) -> str: ...

    @abstractmethod
    def check(self, item: Item, answer: Dict[str, Any]) -> List[str]:
        """Return problems with the answer; empty list = accepted."""

    @abstractmethod
    def fallback(self, item: Item) -> Dict[str, Any]:
        """Safe deterministic answer when AI cannot be trusted for this item."""

    def unsure(self, answer: Dict[str, Any]) -> bool:
        return answer.get("confidence") == "low"

    def examples(self) -> List[str]:
        return []

    def parse(self, text: str) -> Dict[str, Dict[str, Any]]:
        """Default format: {"answers": [{"id": "...", ...}, ...]}."""
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("answer has no JSON object")
        data = json.loads(text[start:end + 1])
        answers = data.get("answers")
        if not isinstance(answers, list):
            raise ValueError("answer JSON has no 'answers' list")
        return {str(a["id"]): a for a in answers if isinstance(a, dict) and "id" in a}


class StepRunner:
    def __init__(self, llm: Optional[LLM], store: Optional[Store] = None, migration_id: str = ""):
        self.llm = llm
        self.store = store
        self.mid = migration_id

    def run(self, step: AgentStep, items: List[Item]) -> List[Outcome]:
        done: Dict[str, Outcome] = {}
        pending: List[Tuple[Item, List[str]]] = [(i, []) for i in items]

        local_only = bool(self.store and self.mid and self.store.policy(self.mid) == "local_only")
        if local_only:  # enforced here, for every agent: nothing leaves this machine
            pending = [(i, ["Not sent: this migration's data policy is local only"]) for i in items]
        elif self.llm is None:  # AI switched off: every item takes the safe default
            pending = [(i, ["AI is switched off"]) for i in items]
        else:
            for level in range(step.levels):
                if not pending:
                    break
                retry: List[Tuple[Item, List[str]]] = []
                for batch in self._batches(step, pending, level):
                    retry.extend(self._ask(step, batch, level, done))
                pending = retry

        for item, errors in pending:
            done[item.id] = Outcome(item.id, step.fallback(item), "fallback", -1, True, errors)
        return [done[i.id] for i in items]

    # ---- internals ---------------------------------------------------------

    def _batches(self, step: AgentStep, pending, level: int):
        if level > 0:  # escalation: each failing item on its own
            return [[p] for p in pending]
        batches, cur, size = [], [], 0
        for item, errs in pending:
            n = len(step.render_item(item, 0, errs))
            if cur and (len(cur) >= step.batch_items or size + n > step.batch_chars):
                batches.append(cur)
                cur, size = [], 0
            cur.append((item, errs))
            size += n
        if cur:
            batches.append(cur)
        return batches

    def _ask(self, step: AgentStep, batch, level: int, done: Dict[str, Outcome]):
        system = step.system_prompt()
        user = step.task_prompt([step.render_item(i, level, e) for i, e in batch], step.examples())
        failed: List[Tuple[Item, List[str]]] = []
        checks: Dict[str, List[str]] = {}
        text, error = None, None
        try:
            text = self.llm.complete(system, user)  # type: ignore[union-attr]
            answers = step.parse(text)
        except LLMError as e:
            error = f"AI call failed: {e}"
        except (ValueError, KeyError, TypeError) as e:
            error = f"Answer could not be read: {e}"

        for item, _ in batch:
            if error:
                errs = [error]
            else:
                ans = answers.get(item.id)
                errs = ["No answer was given for this item"] if ans is None else step.check(item, ans)
            checks[item.id] = errs
            if errs:
                failed.append((item, errs))
            else:
                done[item.id] = Outcome(item.id, ans, "ai" if level == 0 else "ai-escalated",
                                        level, step.unsure(ans))
        self._log(step, level, [i.id for i, _ in batch], system, user, text, checks, error)
        return failed

    def _log(self, step, level, ids, system, user, text, checks, error) -> None:
        if not self.store:
            return
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO ai_calls (migration_id, agent, model, level, item_ids, system_prompt, user_prompt,"
                " answer_text, check_json, error, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self.mid, step.name, getattr(self.llm, "name", None), level, canonical_json(ids), system, user, text,
                 canonical_json(checks), error, now()),
            )
