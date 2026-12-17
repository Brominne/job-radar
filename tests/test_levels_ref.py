"""Ladders built on the server from levels.db, and the estimate using them."""
import json
import math
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from jobtracker.salary import estimate as E
from jobtracker.salary import levels_ref as R
from jobtracker.salary.levels_pull import DDL
from tests.test_salary_estimate import MODEL, job


def make_levels_db(path, rows):
    """rows: (slug, key, family, location, [(level name, order, base), ...])"""
    c = sqlite3.connect(path)
    c.executescript(DDL)
    for slug, key, fam, loc, levels in rows:
        c.execute("INSERT OR IGNORE INTO levels_companies VALUES (?, ?, ?, '', '{}', 'x')", (slug, slug, json.dumps([key])))
        for name, order, base in levels:
            c.execute("INSERT OR REPLACE INTO levels_ladders VALUES (?, ?, ?, ?, 'x')", (slug, fam, name, order))
            c.execute("INSERT INTO levels_salary_aggregates (company_slug, job_family_slug, location_slug, level_name, median_tc, avg_base, "
                      "currency, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'USD', 'x')", (slug, fam, loc, name, base * 1.3, base))
    c.commit()
    c.close()


SWE = [("Software Engineer", 0, 60000), ("Senior Software Engineer", 1, 90000), ("Staff Software Engineer", 2, 85000)]


class Ladders(unittest.TestCase):
    def test_build(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "levels.db"
            make_levels_db(db, [("newco-inc", "newco", "software-engineer", "singapore", SWE),
                                ("newco-inc", "newco", "software-engineer", "san-francisco-bay-area", [(n, o, b * 2) for n, o, b in SWE]),
                                ("newco-inc", "newco", "sales", "singapore", [("Account Executive", 0, 70000)])])
            lad = R.ladders(db)
        self.assertEqual(set(lad), {"newco|software-engineer|sg", "newco|software-engineer|us"})   # Bay Area stands in; sales is not priced
        sg = lad["newco|software-engineer|sg"]
        self.assertEqual([x for x, _y in sg], sorted(x for x, _y in sg))
        self.assertLessEqual(abs(sg[1][0] - 3.0), 0.3)                                       # "Senior" is about level 3
        self.assertAlmostEqual(sg[0][1], round(math.log(60000), 4))
        self.assertEqual(sg[1][1], sg[2][1])                                                  # pay made non-decreasing (pava)

    def test_pava(self):
        self.assertEqual(R.pava([1, 3, 2, 4]), [1, 2.5, 2.5, 4])
        self.assertEqual(R.pava([3, 2, 1]), [2, 2, 2])


class EstimateUsesIt(unittest.TestCase):
    def test_new_company_and_newer_data(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "model.json").write_text(json.dumps(MODEL), encoding="utf-8")
            self.assertEqual(E.explain(job("freshco"), E.model(Path(d) / "model.json"))[1], "no-data")
            make_levels_db(Path(d) / "levels.db", [("fresh-co", "freshco", "software-engineer", "singapore", SWE),
                                                   ("acme-corp", "acme", "software-engineer", "singapore",
                                                    [("Software Engineer", 0, 50000), ("Senior Software Engineer", 1, 120000)])])
            os.utime(Path(d) / "model.json")
            m = E.model(Path(d) / "model.json")
            e = E.estimate(job("freshco"), m)                                                 # "Senior Software Engineer"
            self.assertEqual(e["tier"], "1")
            self.assertTrue(6000 < e["mid"] <= 8750, e["mid"])                               # on its ladder: 60,000 .. 87,500 x 1.2 / 12
            self.assertEqual(E.estimate(job(), m)["mid"], 12000)                              # acme: levels.db replaces model.json's 100,000
            self.assertEqual(m["levels_db"], {"ladders": 2, "new": 1})
        E.model()

    def test_a_broken_levels_db_is_left_out(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "model.json").write_text(json.dumps(MODEL), encoding="utf-8")
            (Path(d) / "levels.db").write_bytes(b"not a database")
            m = E.model(Path(d) / "model.json")
            self.assertEqual(E.estimate(job(), m)["tier"], "1")
            self.assertNotIn("levels_db", m)
        E.model()


class Signature(unittest.TestCase):
    def test_changes_with_the_data(self):
        a = E.signature()
        self.assertEqual(a, E.signature())
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "model.json").write_text(json.dumps(MODEL), encoding="utf-8")
            orig = E.MODEL_PATH
            E.MODEL_PATH = Path(d) / "model.json"
            try:
                b = E.signature()
                os.utime(E.MODEL_PATH, (1, 1))
                self.assertNotEqual(b, E.signature())
            finally:
                E.MODEL_PATH = orig
        self.assertEqual(a, E.signature())


if __name__ == "__main__":
    unittest.main()
