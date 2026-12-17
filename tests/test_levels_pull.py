"""The Levels.fyi top-up: what it asks for, in what order, what it writes, how it stops and resumes. No network."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from jobtracker.salary import levels_pull as LP


class FakeClient:
    """Answers like the Levels.fyi MCP. quota_after: raise QuotaUsedUp after that many requests."""

    def __init__(self, quota_after=10**6):
        self.calls, self.used, self.quota_after = [], 0, quota_after

    def tool(self, name, args):
        if self.used >= self.quota_after:
            raise LP.QuotaUsedUp("You have hit the monthly rate limit")
        self.used += 1
        self.calls.append((name, args))
        if name == "search-companies":
            return [{"slug": "dell-technologies", "name": "Dell"}] if args["searchText"] == "Dell" else []
        if name == "get-company-levels":
            return {"companies": [{"companySlug": s, "levels": [{"level": "L1", "order": 1}, {"level": "L2", "order": 2}]}
                                  for s in args["companySlugs"] if s == "dell-technologies" and args["jobFamilySlug"] == "software-engineer"]}
        if name == "get-salaries-by-company-level":
            out = []
            for s in args["companySlugs"]:
                if s == "ocbc" and args["jobFamilySlug"] == "software-engineer" or s == "dell-technologies":
                    out.append({"companySlug": s, "levels": [{"level": "AVP", "averageBaseSalary": 70000, "medianTotalCompensation": 90000}]})
            return {"currency": "USD", "companies": out}
        raise AssertionError(name)


def make_dbs(d):
    jobs = sqlite3.connect(Path(d) / "jobs.db")
    jobs.executescript("""
      CREATE TABLE sources (id INTEGER PRIMARY KEY, key TEXT, name TEXT);
      CREATE TABLE jobs (id INTEGER PRIMARY KEY, source_id INTEGER, status TEXT);
      CREATE TABLE job_locations (job_id INTEGER, country TEXT);
      INSERT INTO sources VALUES (1, 'dell', 'Dell'), (2, 'ocbc', 'OCBC'), (3, 'grab', 'Grab'), (4, 'tiny', 'Tiny Co');
      INSERT INTO jobs VALUES (1, 1, 'open'), (2, 1, 'open'), (3, 2, 'open'), (4, 3, 'open'), (5, 4, 'closed');
      INSERT INTO job_locations VALUES (1, 'SG'), (2, 'SG'), (3, 'SG'), (4, 'SG'), (5, 'SG');""")
    jobs.commit()
    jobs.close()
    lv = sqlite3.connect(Path(d) / "levels.db")
    lv.executescript(LP.DDL + """
      INSERT INTO levels_companies VALUES ('ocbc', 'OCBC', '["ocbc"]', '', '{}', 'x'), ('grab', 'Grab', '["grab"]', '', '{}', 'x');
      INSERT INTO levels_salary_aggregates (company_slug, job_family_slug, location_slug, level_name, currency, updated_at)
        VALUES ('grab', 'software-engineer', 'singapore', 'G3', 'USD', 'x');""")
    lv.commit()
    lv.close()
    return Path(d) / "levels.db", Path(d) / "jobs.db", Path(d) / "state.json"


class TopUp(unittest.TestCase):
    def test_targets(self):
        with tempfile.TemporaryDirectory() as d:
            with LP.TopUp(FakeClient(), *make_dbs(d), log=lambda *a: None) as t:
                unmatched, nopay = t.targets()
            self.assertEqual([k for k, _n, _c in unmatched], ["dell"])          # closed-only "tiny" and matched "ocbc" are not searched
            self.assertEqual(nopay, {"ocbc": 1})                               # Grab has pay data

    def test_run_writes_what_levels_fyi_has(self):
        with tempfile.TemporaryDirectory() as d:
            ldb, jdb, state = make_dbs(d)
            c = FakeClient()
            with LP.TopUp(c, ldb, jdb, state, log=lambda *a: None) as t:
                summary = t.run()
            L = sqlite3.connect(ldb)
            keys = json.loads(L.execute("SELECT source_keys_json FROM levels_companies WHERE company_slug='dell-technologies'").fetchone()[0])
            n_ladder = L.execute("SELECT COUNT(*) FROM levels_ladders WHERE company_slug='dell-technologies'").fetchone()[0]
            pay = set(L.execute("SELECT company_slug, job_family_slug, location_slug FROM levels_salary_aggregates WHERE company_slug != 'grab'"))
            L.close()
            self.assertEqual(keys, ["dell"])
            self.assertEqual(n_ladder, 2)
            self.assertIn(("ocbc", "software-engineer", "singapore"), pay)           # a company without a ladder, found by the probe
            self.assertIn(("dell-technologies", "software-engineer", "united-states"), pay)
            self.assertNotIn(("dell-technologies", "sales", "singapore"), pay)      # no ladder for that family: not asked
            asked = [a for n, a in c.calls if n == "get-salaries-by-company-level"]
            self.assertEqual(sum(1 for a in asked if "ocbc" in a["companySlugs"] and a["jobFamilySlug"] == "software-engineer"
                                 and a["locationSlug"] == "singapore"), 1)           # the probe is not repeated
            self.assertEqual(summary["new_companies"], 1)
            self.assertEqual(summary["requests"] if "requests" in summary else c.used, c.used)

    def test_resumes_after_the_quota_runs_out(self):
        with tempfile.TemporaryDirectory() as d:
            ldb, jdb, state = make_dbs(d)
            first = FakeClient(quota_after=5)
            with self.assertRaises(LP.QuotaUsedUp), LP.TopUp(first, ldb, jdb, state, log=lambda *a: None) as t:
                t.run()
            second = FakeClient()
            with LP.TopUp(second, ldb, jdb, state, log=lambda *a: None) as t:
                t.run()
            self.assertEqual(first.calls[:5], first.calls)
            self.assertFalse(set(map(json.dumps, first.calls)) & set(map(json.dumps, second.calls)))   # nothing asked twice
            full = FakeClient()
            with tempfile.TemporaryDirectory() as d2, LP.TopUp(full, *make_dbs(d2), log=lambda *a: None) as t:
                t.run()
            self.assertEqual(len(first.calls) + len(second.calls), len(full.calls))

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            ldb, jdb, state = make_dbs(d)
            with LP.TopUp(FakeClient(), ldb, jdb, state, dry_run=True, log=lambda *a: None) as t:
                t.run()
            L = sqlite3.connect(ldb)
            n = L.execute("SELECT COUNT(*) FROM levels_ladders").fetchone()[0]
            L.close()
            self.assertEqual(n, 0)
            self.assertFalse(state.exists())

    def test_quota_text_is_recognised(self):
        self.assertTrue(LP.QUOTA.search("Error: You have hit the monthly rate limit. Please reach out to team@levels.fyi for paid access."))


if __name__ == "__main__":
    unittest.main()
