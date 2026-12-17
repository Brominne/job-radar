"""Regression tests: parsers against stored real postings, plus key helpers.

    python -m unittest discover -s tests -v
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobtracker.http import Robots  # noqa: E402
from jobtracker.review.core import evidence_found, _norm  # noqa: E402
from jobtracker.sources import get_source  # noqa: E402
from jobtracker.sources.ats import workday_ids  # noqa: E402
from jobtracker.sources.common import (clean_requisition, clean_title, in_scope, loc, make_record,  # noqa: E402
                                       norm_employment, norm_workplace)
from jobtracker.textutil import min_years, salary_period  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"


class ParserSnapshots(unittest.TestCase):
    def test_every_source_matches_its_snapshot(self):
        files = sorted(FIXTURES.glob("*.json"))
        self.assertTrue(files, "no fixtures; run tests/make_fixtures.py")
        for f in files:
            src = get_source(f.stem)
            for case in json.loads(f.read_text(encoding="utf-8")):
                with self.subTest(source=f.stem, job=case["external_id"]):
                    d = src.parse_raw(case["raw"], case["url"])
                    for field, want in case["expected"].items():
                        self.assertEqual(d.get(field), want, f"{f.stem} {case['external_id']} {field}")
                    # every stored posting must still be a Singapore posting with a title and url
                    self.assertTrue(d["title"] and d["url"])
                    self.assertTrue(in_scope(d["locations"]), d["locations_text"])
                    # and its id must satisfy the source's contract
                    self.assertRegex(case["external_id"], "^(?:" + getattr(src, "id_pattern", ".+") + ")$")


class Helpers(unittest.TestCase):
    def test_workday_ids(self):
        self.assertEqual(workday_ids("/job/Singapore-Remote/Senior-Account-Manager_JR2022227-1"),
                         ("JR2022227-1", "JR2022227"))
        self.assertEqual(workday_ids("/job/Singapore-CapitaSky/AI-Compute-Intern_R108149"), ("R108149", "R108149"))
        # a title edit must not change the id
        self.assertEqual(workday_ids("/job/Singapore/Renamed-Title_JR2022227-1")[0], "JR2022227-1")
        # GXS: hyphenated requisitions; their last number is not a posting suffix
        self.assertEqual(workday_ids("/job/Singapore/Senior-Relationship-Manager_R-2026-11-102028"),
                         ("R-2026-11-102028", "R-2026-11-102028"))
        self.assertEqual(workday_ids("/job/Singapore/Operations-Analyst--Contract-_R-2026-11-102027-1"),
                         ("R-2026-11-102027-1", "R-2026-11-102027"))
        self.assertRegex("R-2026-11-102028", "^(?:" + get_source("gxs").id_pattern + ")$")

    def test_robots_longest_match(self):
        r = Robots("User-agent: *\nDisallow: /?\nDisallow: /jobs/results?page=\nAllow: /jobs/results/\n",
                   "PersonalJobTracker")
        self.assertTrue(r.allowed("https://x.com/jobs/results/123-title/"))
        self.assertFalse(r.allowed("https://x.com/jobs/results?page=2"))
        self.assertTrue(r.allowed("https://x.com/"))           # "Disallow: /?" must not mean "/"

    def test_evidence(self):
        hay = _norm("Minimum qualifications:\n• Bachelor’s degree or equivalent practical experience.\n"
                    "• 5 years of experience in sales.")
        self.assertTrue(evidence_found("Bachelor's degree or equivalent practical experience", hay))
        self.assertTrue(evidence_found("5 years of experience in sales", hay))
        self.assertFalse(evidence_found("8 years of experience in sales", hay))
        self.assertFalse(evidence_found("", hay))

    def test_normalizers(self):
        self.assertEqual(norm_employment("Full time"), "full_time")
        self.assertEqual(norm_employment("Intern"), "intern")
        self.assertEqual(norm_employment("Third-party Associate"), "contract")
        self.assertIsNone(norm_employment(None))
        self.assertEqual(norm_workplace("OnSite"), "onsite")
        self.assertEqual(norm_workplace("Hybrid"), "hybrid")
        self.assertEqual(salary_period("US: $138000 - $200000 (USD)", 200000), "year")
        self.assertEqual(salary_period("SGD 6,000 - 8,000 per month", 8000), "month")

    def test_min_years(self):
        self.assertEqual(min_years("4 - 8 years of relevant experience"), 4)        # range: lower end
        self.assertEqual(min_years("3 + years of development experience"), 3)
        self.assertEqual(min_years("2 years+ sourcing"), 2)
        self.assertEqual(min_years("3+ years of management experience and 8+ years of engineering experience"), 8)
        self.assertIsNone(min_years("At least 2 years of university education, or equivalent work experience"))
        self.assertIsNone(min_years("We have built payments for more than 25 years."))
        self.assertEqual(min_years("Minimum requirements\n• 5+ years of marketing\n"
                                   "Preferred qualifications:\n• 7+ years of marketing"), 5)

    def test_record_cleanup(self):
        self.assertEqual(clean_title("Architect, APJC Security, APJC Security"), "Architect, APJC Security")
        self.assertEqual(clean_title(" Product Lead,  Payments "), "Product Lead, Payments")
        self.assertIsNone(clean_requisition("See Opening ID"))
        self.assertEqual(clean_requisition("JR2008123"), "JR2008123")
        d = make_record(title="Network Engineer", url="https://x", locations=[loc("Hybrid"), loc("Singapore")])
        self.assertEqual((d["locations_text"], d["workplace_type"]), ("Singapore", "hybrid"))
        d = make_record(title="AI Compute Intern", url="https://x", locations=[loc("Singapore")],
                        employment_type="full_time")
        self.assertEqual(d["employment_type"], "intern")
        d = make_record(title="Finance Intern", url="https://x", locations=[loc("Singapore")],
                        employment_type="temporary")
        self.assertEqual(d["employment_type"], "intern")
        d = make_record(title="Internal Audit Manager", url="https://x", locations=[loc("Singapore")],
                        employment_type="full_time")
        self.assertEqual(d["employment_type"], "full_time")

    def test_no_control_characters_in_sources(self):
        # guards against shell-escaping accidents turning "\b" into a backspace
        for p in (ROOT / "jobtracker").rglob("*.py"):
            text = p.read_text(encoding="utf-8")
            self.assertFalse(re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text), p)


if __name__ == "__main__":
    unittest.main()
