import json
import re

import pytest

from migrateos.agents.field_designer import FieldDesigner
from migrateos.ai.llm import FakeLLM, LLMError
from migrateos.ai.step import StepRunner
from migrateos.extract import run_extract
from migrateos.plan import approve_plan, build_plan, load_plan
from migrateos.profile import load_cards, run_profile
from migrateos.sources import LocalJsonSource
from migrateos.store import Store
from migrateos.synth.generator import Generator


@pytest.fixture
def synth(tmp_path):
    out = tmp_path / "synth"
    Generator(issues=40, seed=3, big_file_mb=0.2).write(out)
    return out


@pytest.fixture
def scanned(tmp_path, synth):
    store = Store(tmp_path / "m.db")
    src = LocalJsonSource(synth)
    store.create_migration("t", "t", src.kind, src.ref)
    run_extract(store, "t", src, tmp_path / "files")
    run_profile(store, "t")
    yield store
    store.close()


def ids_in(prompt):
    return re.findall(r"Field id (customfield_\d+)", prompt)


# ---- generator -------------------------------------------------------------

def test_generator_is_deterministic(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    Generator(issues=30, seed=9, big_file_mb=0.1).write(a)
    Generator(issues=30, seed=9, big_file_mb=0.1).write(b)
    for name in ("issues.jsonl", "fields.json", "defects.json"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


def test_every_defect_points_at_a_real_issue(synth):
    keys = {json.loads(l)["key"] for l in (synth / "issues.jsonl").read_text().splitlines()}
    defects = json.loads((synth / "defects.json").read_text())
    assert len(defects) == 11
    assert all(d["issue_key"] in keys or d["issue_key"] == "*" for d in defects)


# ---- extract -----------------------------------------------------------------

def test_rescan_is_idempotent_and_detects_changes(tmp_path, synth):
    store = Store(tmp_path / "m.db")
    src = LocalJsonSource(synth)
    store.create_migration("t", "t", src.kind, src.ref)
    first = run_extract(store, "t", src, tmp_path / "files")
    assert first.new == 40 and first.files_stored > 0

    again = run_extract(store, "t", src, tmp_path / "files")
    assert (again.new, again.changed, again.unchanged, again.files_stored) == (0, 0, 40, 0)

    lines = (synth / "issues.jsonl").read_text().splitlines()
    edited = json.loads(lines[0])
    edited["fields"]["summary"] = "Changed in Jira"
    (synth / "issues.jsonl").write_text("\n".join([json.dumps(edited)] + lines[2:]) + "\n")
    third = run_extract(store, "t", src, tmp_path / "files")
    assert third.changed == 1 and len(third.removed) == 1 and third.unchanged == 38
    store.close()


# ---- profile -----------------------------------------------------------------

def test_cards_carry_preprocessed_facts(scanned):
    cards = {c["name"]: c for c in load_cards(scanned, "t")}
    assert "does not parse as a number" in " ".join(cards["Effort (days)"]["notes"]) or \
        "do not parse as a number" in " ".join(cards["Effort (days)"]["notes"])
    assert "Every value parses as a URL." in cards["Customer Ticket"]["notes"]
    assert cards["Cust Impact"]["near_duplicates"] == [["High", "high "]]


# ---- AI step loop --------------------------------------------------------------

GOOD = {
    "customfield_10031": ("select", "Customer impact"),
    "customfield_10032": ("select", "Environment"),
    "customfield_10035": ("url", "Customer ticket"),
    "customfield_10036": ("rich_text", "Effort (days)"),
    "customfield_10037": ("email", "Reviewer email"),
}


def answer(fid, kind=None, name=None, confidence="high"):
    k, n = GOOD[fid]
    return {"id": fid, "notion_type": kind or k, "notion_name": name or n,
            "reason": "fits the values", "confidence": confidence}


def test_only_unclear_fields_reach_the_agent(scanned):
    designer = FieldDesigner(load_cards(scanned, "t"))
    assert sorted(i.id for i in designer.items()) == sorted(GOOD)


def test_failed_check_escalates_with_zoomed_brief(scanned):
    def responder(system, user):
        ids = ids_in(user)
        if "previous answer was rejected" in user:  # escalated: the brief now carries the errors
            return json.dumps({"answers": [answer(i) for i in ids]})
        # first try: wrongly picks Number for Effort (days), which has the value 'two'
        return json.dumps({"answers": [answer(i, kind="number") if i == "customfield_10036" else answer(i)
                                       for i in ids]})

    llm = FakeLLM(responder)
    designer = FieldDesigner(load_cards(scanned, "t"))
    out = {o.item_id: o for o in StepRunner(llm, scanned, "t").run(designer, designer.items())}

    effort = out["customfield_10036"]
    assert effort.source == "ai-escalated" and effort.answer["notion_type"] == "rich_text"
    escalated_prompt = llm.calls[-1][1]
    assert ids_in(escalated_prompt) == ["customfield_10036"]       # asked alone
    assert "'two'" in escalated_prompt and "would lose" in escalated_prompt  # with the reason
    assert all(out[f].source == "ai" for f in GOOD if f != "customfield_10036")
    logged = scanned.all("SELECT level FROM ai_calls ORDER BY id")
    assert [r["level"] for r in logged] == [0, 1]


def test_unreadable_answers_fall_back_safely(scanned):
    llm = FakeLLM(lambda s, u: "Sorry, I think these are text fields.")
    designer = FieldDesigner(load_cards(scanned, "t"))
    out = StepRunner(llm, scanned, "t").run(designer, designer.items())
    assert all(o.source == "fallback" and o.answer["notion_type"] == "rich_text" and o.needs_review for o in out)
    assert len(llm.calls) == 1 + len(GOOD)  # one batch, then each item once, zoomed


def test_model_outage_falls_back(scanned):
    def down(s, u):
        raise LLMError("timeout")
    designer = FieldDesigner(load_cards(scanned, "t"))
    out = StepRunner(FakeLLM(down), scanned, "t").run(designer, designer.items())
    assert {o.source for o in out} == {"fallback"}
    assert "AI call failed: timeout" in out[0].errors


def test_low_confidence_is_flagged_for_a_person(scanned):
    llm = FakeLLM(lambda s, u: json.dumps({"answers": [answer(i, confidence="low") for i in ids_in(u)]}))
    designer = FieldDesigner(load_cards(scanned, "t"))
    out = StepRunner(llm, scanned, "t").run(designer, designer.items())
    assert all(o.source == "ai" and o.needs_review for o in out)


# ---- plan and feedback ------------------------------------------------------------

def test_person_edits_become_examples_for_next_time(scanned):
    draft = build_plan(scanned, "t", llm=None)
    assert sum(e["needs_review"] for e in draft["entries"]) == len(GOOD)

    approved = approve_plan(scanned, "t", draft["version"],
                            {"customfield_10032": {"notion_type": "select", "notion_name": "Environment"}})
    assert approved["status"] == "approved"
    assert scanned.migration("t")["plan_version"] == draft["version"]
    with pytest.raises(ValueError):
        approve_plan(scanned, "t", draft["version"])

    seen = []
    llm = FakeLLM(lambda s, u: seen.append(u) or json.dumps({"answers": [answer(i) for i in ids_in(u)]}))
    build_plan(scanned, "t", llm)
    assert '"Env"' in seen[0] and 'select named "Environment"' in seen[0]
    assert load_plan(scanned, "t")["version"] == draft["version"] + 1
