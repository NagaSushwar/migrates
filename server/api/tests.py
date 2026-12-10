"""The whole demo through the HTTP API, on the simulated Notion."""
import json
import tempfile
import time
from pathlib import Path

from django.test import Client, SimpleTestCase

from . import services


class ApiFlowTest(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = services.DATA
        services.DATA = Path(self.tmp.name)
        self.c = Client(enforce_csrf_checks=True)
        self.c.get("/api/env")
        self.csrf = self.c.cookies["csrftoken"].value

    def tearDown(self):
        services.DATA = self.old
        self.tmp.cleanup()

    def post(self, url, data=None, status=200):
        r = self.c.post(url, json.dumps(data or {}), content_type="application/json", HTTP_X_CSRFTOKEN=self.csrf)
        self.assertEqual(r.status_code, status, r.content[:300])
        return r.json()

    def get(self, url):
        r = self.c.get(url)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def job(self, mid, kind, options=None):
        self.post(f"/api/migrations/{mid}/jobs", {"kind": kind, "options": options or {}})
        for _ in range(600):
            j = self.get(f"/api/migrations/{mid}/jobs/latest")
            if j["state"] != "running":
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail("job did not finish")

    def preflight(self, mid, by="Demo lead"):
        """Run pre-flight, take every recommended option, approve. Returns the approved status."""
        self.job(mid, "preflight", {"ai": "off"})
        st = self.get(f"/api/migrations/{mid}/preflight")
        for f in st["report"]["findings"]:
            for item in f.get("items", []):
                self.assertNotIn("value", item)          # credentials never reach the screen
            if f["needs_decision"]:
                self.post(f"/api/migrations/{mid}/preflight/decide",
                          {"finding_id": f["id"], "choice": f["recommended"], "by": by})
        return self.post(f"/api/migrations/{mid}/preflight/approve", {"version": st["version"], "by": by})

    def wait(self, mid):
        for _ in range(600):
            j = self.get(f"/api/migrations/{mid}/jobs/latest")
            if j["state"] != "running":
                return j
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_csrf_is_required(self):
        r = self.c.post("/api/migrations", "{}", content_type="application/json")
        self.assertEqual(r.status_code, 403)

    def test_demo_end_to_end(self):
        m = self.post("/api/migrations", {"id": "demo", "name": "Demo", "source": {"kind": "synthetic",
                      "issues": 24, "big_file_mb": 21}, "notion": "simulated"})
        self.assertEqual(m["notion"], "simulated")
        self.post("/api/migrations", {"id": "demo", "source": {"kind": "synthetic"}}, status=400)

        scan = self.job("demo", "scan")
        self.assertEqual(scan["issues"], 24)
        self.job("demo", "plan", {"ai": "off"})
        p = self.get("/api/migrations/demo/plan")["plan"]
        self.assertEqual(p["status"], "draft")
        edits = {"customfield_10032": {"notion_type": "select", "notion_name": "Environment"}}
        self.post("/api/migrations/demo/plan/approve", {"version": p["version"], "edits": edits})

        people = self.job("demo", "people")
        self.assertGreaterEqual(people["by_email"], 3)
        self.post("/api/migrations/demo/jobs", {"kind": "run", "options": {"limit": 5}})
        j = self.wait("demo")
        self.assertEqual(j["state"], "failed")
        self.assertIn("pre-flight", j["error"])                 # nothing is written before approval
        self.post("/api/migrations/demo/policy", {"policy": "local_only"})
        approved = self.preflight("demo")
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(self.get("/api/migrations/demo")["preflight"]["ready"], True)
        self.job("demo", "run", {"limit": 5, "workers": 2})
        self.assertEqual(self.get("/api/migrations/demo")["counts"]["pages"], 5)
        run = self.job("demo", "run")
        self.assertEqual(run["failed"], [])
        v = self.job("demo", "verify", {"ai": "off"})
        self.assertTrue(v["totals_ok"])

        led = self.get("/api/migrations/demo/ledger?view=open")
        self.assertGreater(led["total"], 0)
        self.post("/api/migrations/demo/ledger/accept-expected", {"by": "Demo lead"})
        open_rows = self.get("/api/migrations/demo/ledger?view=open&limit=500")["rows"]
        self.post("/api/migrations/demo/ledger/decide", {"items": [[r["issue_key"], r["field_id"]] for r in open_rows],
                  "decision": "accepted", "by": "Demo lead", "note": "Reviewed"} if open_rows else
                  {"items": [["x", "y"]], "decision": "accepted", "by": "Demo lead"})
        rep = self.get("/api/migrations/demo/report")
        self.assertTrue(rep["summary"]["ready"], rep["summary"]["criteria"])
        sig = self.post("/api/migrations/demo/signoff", {"signer": "Demo lead", "role": "Approver"})
        self.assertEqual(sig["version"], 1)
        html = self.c.get("/api/migrations/demo/reports/1.html")
        self.assertIn(b"Signed", html.content)
        self.assertIn("default-src 'none'", html["Content-Security-Policy"])
        csv = self.c.get("/api/migrations/demo/ledger.csv")
        self.assertTrue(csv.content.startswith(b"issue_key,field_id"))
        rec = self.job("demo", "publish")
        self.assertTrue(rec["page_id"])
        self.assertIsNotNone(self.get("/api/migrations/demo/jobs/latest"))

    def test_stop_and_resume_a_run(self):
        self.post("/api/migrations", {"id": "stopme", "source": {"kind": "synthetic", "issues": 40}})
        self.job("stopme", "scan")
        self.job("stopme", "plan")
        p = self.get("/api/migrations/stopme/plan")["plan"]
        self.post("/api/migrations/stopme/plan/approve", {"version": p["version"], "edits": {}})
        self.preflight("stopme")
        self.post("/api/migrations/stopme/jobs", {"kind": "run", "options": {}})
        self.post("/api/migrations/stopme/jobs/stop")
        for _ in range(600):
            j = self.get("/api/migrations/stopme/jobs/latest")
            if j["state"] != "running":
                break
            time.sleep(0.05)
        self.assertIn(j["state"], ("stopped", "done"))
        self.job("stopme", "run")
        self.assertEqual(self.get("/api/migrations/stopme")["counts"]["pages"], 40)
