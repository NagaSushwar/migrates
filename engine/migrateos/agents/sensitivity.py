"""Sensitivity checker: is this value a working credential, or an example?

Rules already settled everything they can (sensitive.py): certain formats are credentials, obvious
placeholders are not. What reaches the agent is the real question of meaning, e.g. 'mongodb://admin:⟦…⟧@
10.0.4.12:27017' inside a bug report. The agent never sees the value: only its shape (length, character
kinds, randomness) and the masked words around it. It must quote words from that excerpt that support its
verdict; code checks the quote is really there. On escalation the excerpt is the same but the errors are
added; after that, the item stays 'unsure' and a person decides (the safe default is to treat it as real).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from ..ai.step import AgentStep, Item
from ..compare import normalize

VERDICTS = ("real", "example", "unsure")


class SensitivityChecker(AgentStep):
    name = "A12-sensitivity"
    batch_items = 10
    batch_chars = 8_000

    def system_prompt(self) -> str:
        return (
            "You help a data migration avoid copying live credentials into a new tool. Each item is a short, "
            "masked excerpt of a Jira ticket. One value is hidden as ⟦VALUE UNDER REVIEW: …⟧ with its shape "
            "(length, kinds of characters, randomness). You never see the value itself.\n"
            "Decide whether that value is likely a working credential (real) or an example, placeholder, test "
            "fixture or documentation (example).\n"
            "Signals for example: tutorials, 'for example', localhost or 127.0.0.1 in a test, test fixtures, "
            "docs, low randomness, words like dummy/test/sample nearby.\n"
            "Signals for real: production or customer hosts, 'our', 'prod', 'staging', a high-randomness value, "
            "a ticket asking someone to rotate or remove it, a pasted log from a live system.\n"
            "Rules:\n1. verdict: real, example or unsure. When in doubt, use unsure: a person will look.\n"
            "2. quote: copy a short exact phrase (3-12 words) from the excerpt that supports your verdict. "
            "Do not quote the ⟦…⟧ marker.\n3. reason: one line.\n4. Reply with JSON only."
        )

    def render_item(self, item: Item, level: int, errors: List[str]) -> str:
        d = item.data
        lines = [f"Item {item.id}", f"- What rules found: {d['kind']}", f"- Value shape: {d['shape']}",
                 f"- Excerpt: {d['excerpt']}"]
        if level > 0:
            lines.append("- Your previous answer was rejected because: " + " ".join(errors))
        return "\n".join(lines)

    def task_prompt(self, briefs: List[str], examples: List[str]) -> str:
        return "\n".join(["Review each item below.", "", "\n\n".join(briefs), "",
                          'Answer format: {"answers": [{"id": "<item id>", "verdict": "real|example|unsure", '
                          '"quote": "...", "reason": "<one line>"}]}'])

    def check(self, item: Item, answer: Dict[str, Any]) -> List[str]:
        errs = []
        if answer.get("verdict") not in VERDICTS:
            errs.append(f"verdict must be one of {', '.join(VERDICTS)}.")
        if not str(answer.get("reason") or "").strip():
            errs.append("reason is empty.")
        q = normalize(str(answer.get("quote") or ""))
        shown = normalize(item.data["excerpt"])
        unmasked = normalize(re.sub(r"⟦[^⟧]*⟧", "", item.data["excerpt"]))   # a quote may skip the marker
        if not q:
            errs.append("quote is empty.")
        elif "⟦" in q or (q.casefold() not in shown.casefold() and q.casefold() not in unmasked.casefold()):
            errs.append(f"quote \"{q[:60]}\" is not an exact phrase from the excerpt.")
        return errs

    def unsure(self, answer: Dict[str, Any]) -> bool:
        return answer.get("verdict") == "unsure"

    def fallback(self, item: Item) -> Dict[str, Any]:
        return {"verdict": "unsure", "reason": "Not decided; treat as a credential until a person looks"}
