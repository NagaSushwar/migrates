"""Decisions, go/no-go criteria and signing."""
import pytest

from migrateos.load import Loader
from migrateos.notion.fake import FakeNotion
from migrateos.report import accept_expected, criteria, decide, render, report_state, sign, summary
from migrateos.verify import Verifier


@pytest.fixture
def verified(env):
    store, files = env
    fake = FakeNotion()
    Loader(store, "t", fake, files, fake.parent_page).run()
    Verifier(store, "t", fake).run()
    return store, fake


def flagged(store):
    return [(r["issue_key"], r["field_id"]) for r in store.all(
        "SELECT * FROM ledger WHERE needs_review = 1 AND user_review IS NULL")]


def test_cannot_sign_until_every_flagged_item_has_a_decision(verified):
    store, _ = verified
    assert not summary(store, "t")["ready"]
    with pytest.raises(ValueError, match="flagged item(s)? (has|have) no decision"):
        sign(store, "t", "Asha Rao", "Migration lead")
    accept_expected(store, "t", "Asha Rao")
    left = flagged(store)
    assert left and all(f == "description" for _, f in left)    # changed text nobody has read stays open
    decide(store, "t", left, "accepted", "Asha Rao", "Read both sides; callout keeps the warning")
    names = {c.name: c.passed for c in criteria(store, "t")}
    assert all(names.values()), names
    sig = sign(store, "t", "Asha Rao", "Migration lead")
    assert sig["version"] == 1 and report_state(store, "t")["current"]
    assert store.migration("t")["state"] == "signed"


def test_report_goes_out_of_date_when_the_ledger_changes(verified):
    store, fake = verified
    accept_expected(store, "t", "A")
    decide(store, "t", flagged(store), "accepted", "A")
    sign(store, "t", "A", "Lead")
    Verifier(store, "t", fake).run()                                # same facts: still current
    assert report_state(store, "t")["current"]
    pid = next(iter(fake.pages))
    fake.pages[pid]["properties"]["Name"]["title"][0]["text"]["content"] = "edited in Notion"
    Verifier(store, "t", fake).run()
    assert report_state(store, "t")["current"] is False
    assert not summary(store, "t")["ready"]                          # the new finding needs a decision


def test_critical_items_waiting_for_repair_block_signing(verified):
    store, fake = verified
    pid, p = next((pid, p) for pid, p in fake.pages.items() if "Story Points" in p["properties"])
    p["properties"]["Story Points"]["number"] += 1
    Verifier(store, "t", fake).run()
    accept_expected(store, "t", "A")
    crit = [(r["issue_key"], r["field_id"]) for r in store.all("SELECT * FROM ledger WHERE severity = 'critical'"
                                                               " AND status = 'changed'")]
    decide(store, "t", crit, "repair_planned", "A")
    decide(store, "t", flagged(store), "accepted", "A")
    assert {c.name: c.passed for c in criteria(store, "t")}["No critical item is waiting for repair"] is False


def test_rescan_after_verify_makes_verification_stale(verified):
    store, _ = verified
    with store.tx() as c:
        c.execute("UPDATE snapshot_issues SET scanned_at = '9999-01-01T00:00:00+00:00' WHERE issue_key = 'DEMO-1'")
    assert {c.name: c.passed for c in criteria(store, "t")}["Verification is current"] is False


def test_report_html_is_self_contained_and_escaped(verified):
    store, _ = verified
    decide(store, "t", flagged(store)[:1], "manual_task", "<script>x</script>", "check")
    doc = render(store, "t")
    assert doc.startswith("<!doctype html>") and "<script>" not in doc and "&lt;script&gt;" in doc
    assert "Ready to sign" in doc and "Manual task assigned" in doc and "Ledger fingerprint" in doc
