"""A11 meaning checker.

Code has already decided the status of every ledger entry. For changed page
text, a question remains that code cannot answer: does the Notion version still
mean the same thing? ("AT RISK" lost its red colour; a panel became a callout;
some words went missing.) Only those entries reach the agent.

Preparing the input: the agent never gets whole pages. Code lines up the two
word lists and cuts out only the regions that differ, plus the conversions
code already detected. On escalation, the window is widened and the exact
check errors are added. Every verdict must quote both sides; code checks the
quotes really appear in what it was shown. The ledger status never changes:
the verdict is advice for the person who signs off.
"""
from __future__ import annotations

import difflib
from typing import Any, Dict, List, Tuple

from ..ai.step import AgentStep, Item
from ..compare import normalize, words

VERDICTS = ("same", "different", "unsure")
WINDOW = {0: 12, 1: 40}          # words of context around each difference (starting values)
MAX_CHARS = {0: 700, 1: 2500}    # per side


def candidates(entries: List[Any]) -> List[Tuple[Any, Dict[str, Any]]]:
    """Changed page text only. Comments (attribution only), people-as-names and case merges are
    fully explained by code, so they never reach the agent."""
    out = []
    for e in entries:
        if e.status == "changed" and e.item_type == "body":
            out.append((e, {"key": e.issue_key, "field": e.field_id, "source": e.full_source,
                            "notion": e.full_notion, "code_found": e.reason}))
    return out


def focus(src: List[str], dst: List[str], radius: int, limit: int) -> Tuple[str, str]:
    """Excerpts of both sides around every region where the words differ."""
    sm = difflib.SequenceMatcher(None, src, dst, autojunk=False)
    a_spans, b_spans = [], []
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op != "equal":
            a_spans.append((max(0, a1 - radius), min(len(src), a2 + radius)))
            b_spans.append((max(0, b1 - radius), min(len(dst), b2 + radius)))
    if not a_spans:  # same words, different form: show the start of both
        a_spans, b_spans = [(0, min(len(src), radius * 4))], [(0, min(len(dst), radius * 4))]
    return _cut(src, a_spans, limit), _cut(dst, b_spans, limit)


def _cut(ws: List[str], spans: List[Tuple[int, int]], limit: int) -> str:
    merged: List[List[int]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    text = " … ".join(" ".join(ws[s:e]) for s, e in merged)
    return text if len(text) <= limit else text[:limit - 1] + "…"


class MeaningChecker(AgentStep):
    name = "A11-meaning-checker"
    batch_items = 6

    def __init__(self) -> None:
        self.shown: Dict[Tuple[str, int], Tuple[str, str]] = {}

    def system_prompt(self) -> str:
        return (
            "You review content moved from Jira to Notion. For each item you get excerpts of the Jira text and "
            "the Notion text around the places where they differ, and the conversions code already found.\n"
            "Decide whether a reader of the Notion version would understand the same thing as a reader of Jira.\n"
            "Rules:\n"
            "1. verdict: same, different or unsure. Formatting alone (a panel shown as a callout, a status shown "
            "as text) is 'same' unless it loses information a reader needs, such as a warning or a status colour "
            "that carries meaning on its own.\n"
            "2. Missing words that carry facts (numbers, names, steps, conditions) make it 'different'.\n"
            "3. quote_jira and quote_notion: copy a short exact phrase from each excerpt that supports your verdict.\n"
            "4. Use unsure when the excerpts are not enough to tell.\n"
            "5. Reply with JSON only."
        )

    def render_item(self, item: Item, level: int, errors: List[str]) -> str:
        d = item.data
        lvl = min(level, 1)
        src, dst = focus(words(d["source"]), words(d["notion"]), WINDOW[lvl], MAX_CHARS[lvl])
        self.shown[(item.id, level)] = (src, dst)
        lines = [f"Item {item.id}",
                 f"- Code found: {d['code_found']}",
                 f"- Jira excerpt: {src}",
                 f"- Notion excerpt: {dst}"]
        if level > 0:
            lines.append("- (Wider excerpts than before.) Your previous answer was rejected because: " + " ".join(errors))
        return "\n".join(lines)

    def task_prompt(self, briefs: List[str], examples: List[str]) -> str:
        return "\n".join(["Check each item below.", "", "\n\n".join(briefs), "",
                          'Answer format: {"answers": [{"id": "<item id>", "verdict": "same|different|unsure", '
                          '"quote_jira": "...", "quote_notion": "...", "reason": "<one line>"}]}'])

    def check(self, item: Item, answer: Dict[str, Any]) -> List[str]:
        errs = []
        if answer.get("verdict") not in VERDICTS:
            errs.append(f"verdict must be one of {', '.join(VERDICTS)}.")
        if not str(answer.get("reason") or "").strip():
            errs.append("reason is empty.")
        shown = [v for (iid, _), v in self.shown.items() if iid == item.id]
        src_all = " ".join(s for s, _ in shown)
        dst_all = " ".join(d for _, d in shown)
        for side, text, quote in (("quote_jira", src_all, answer.get("quote_jira")),
                                  ("quote_notion", dst_all, answer.get("quote_notion"))):
            q = normalize(str(quote or ""))
            if not q:
                errs.append(f"{side} is empty.")
            elif q.casefold() not in normalize(text).casefold() and \
                    " ".join(words(q)).casefold() not in " ".join(words(text)).casefold():
                errs.append(f"{side} \"{q[:60]}\" is not in the excerpt you were given.")
        return errs

    def unsure(self, answer: Dict[str, Any]) -> bool:
        return answer.get("verdict") == "unsure"

    def fallback(self, item: Item) -> Dict[str, Any]:
        return {"verdict": "unchecked", "reason": "Not checked by AI; a person should compare both sides"}
