import pytest

from migrateos.extract import run_extract
from migrateos.plan import approve_plan, build_plan
from migrateos.profile import run_profile
from migrateos.sources import LocalJsonSource
from migrateos.store import Store
from migrateos.synth.generator import Generator

EDITS = {
    "customfield_10031": {"notion_type": "select", "notion_name": "Customer impact"},
    "customfield_10032": {"notion_type": "select", "notion_name": "Environment"},
    "customfield_10035": {"notion_type": "url", "notion_name": "Customer ticket"},
    "customfield_10037": {"notion_type": "email", "notion_name": "Reviewer email"},
}


@pytest.fixture
def env(tmp_path):
    out = tmp_path / "synth"
    Generator(issues=40, seed=3, big_file_mb=21).write(out)
    store = Store(tmp_path / "m.db")
    src = LocalJsonSource(out)
    store.create_migration("t", "t", src.kind, src.ref)
    run_extract(store, "t", src, tmp_path / "files")
    run_profile(store, "t")
    draft = build_plan(store, "t", llm=None)
    approve_plan(store, "t", draft["version"], EDITS)
    store.synth = out
    yield store, tmp_path / "files"
    store.close()


