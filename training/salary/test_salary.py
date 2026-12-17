"""Checks for the salary building blocks.

    python -m unittest training.salary.test_salary          (numpy-dependent cases skip without numpy)
"""
import math
import unittest

from training.salary import taxonomy as T

try:
    import numpy as np
    from training.salary import diagnose as D
    from training.salary import levelmap as LM
except ImportError:                                   # the stdlib-only Python on Windows / the servers
    np = None


class Families(unittest.TestCase):
    CASES = [
        ("Senior Software Engineer, Data Platform & AI Enablement", None, "software-engineer"),
        ("Engineering Manager, Serverless Compute Platform", None, "software-engineering-manager"),
        ("Technical Program Manager, Infrastructure", None, "technical-program-manager"),
        ("Product Manager, Card Networks", None, "product-manager"),
        ("Senior Product Marketing Manager", None, "marketing"),
        ("Commercial Counsel, Product Partnerships", None, "legal"),
        ("Sr. Solutions Architect", None, "solution-architect"),
        ("Enterprise Account Executive, Vietnam", None, "sales"),
        ("Relationship Manager, Private Wealth (Indonesia Market)", "bank", "sales"),
        ("Senior Compliance Analyst, Special Investigations", None, "compliance-risk"),
        ("Manager, Technical Recruiting", None, "people"),
        ("Director, Revenue Accounting", None, "finance"),
        ("Senior Product Designer, Coinbase One", None, "product-designer"),
        ("Research Scientist, Interpretability", None, "data-scientist"),
        ("Quantitative Researcher (Mid-Freq)", None, "trading-investment"),
        ("Executive Assistant - APJ Professional Services", None, "admin"),
        ("Staff Silicon Design Engineer - Physical Design", "semi", "hardware-engineer"),
        ("Senior Product Development Engineer (ATE)", "semi", "hardware-engineer"),
        ("Senior Product Engineer, Education", "us-growth", "software-engineer"),     # not hardware outside chip makers
        ("Senior/Staff Engineer, Growth", "crypto", "software-engineer"),
        ("Policy Manager, Youth Safety & Well-being", "cn-tech", "policy-trust-safety"),
    ]

    def test_family(self):
        for title, group, want in self.CASES:
            self.assertEqual(T.family_of(title, group), want, title)

    def test_every_family_is_known(self):
        for title, group, _want in self.CASES:
            self.assertIn(T.family_of(title, group), T.FAMILIES)


class Seniority(unittest.TestCase):
    def test_title_words(self):
        for title, want in (("Senior Software Engineer", 3.0), ("Staff Software Engineer - IAM", 4.0),
                            ("Senior Staff Security Engineer, AI Security", 5.0), ("Principal Software Engineer, Tooling", 6.0),
                            ("Senior/Staff Software Engineer, Trading Services", 3.5), ("Software Engineer III", 2.7),
                            ("Product Manager II, Advanced Trading", 2.0), ("Junior SRE", 1.0), ("Software Engineer Intern", 0.0),
                            ("Director, Finance Systems - QTC", 6.0), ("Senior Director, Security Engineering (PSIRT)", 7.0)):
            self.assertEqual(T.seniority_of(title)[0], want, title)

    def test_ic_titles_with_manager_are_not_people_managers(self):
        for title in ("Product Manager, Card Networks", "Technical Program Manager, Infrastructure",
                      "Senior Customer Success Manager - FSI", "Policy Manager, Account - Integrity"):
            self.assertEqual(T.seniority_of(title)[1], "ic", title)
        for title in ("Senior Manager, Sanctions Regulatory Analysis", "Engineering Manager, Cooperative Systems",
                      "Head of Engineering, Payments Platform", "Manager, Technical Recruiting"):
            self.assertEqual(T.seniority_of(title)[1], "mgmt", title)

    def test_bank_vp_is_a_mid_career_rank(self):
        self.assertEqual(T.seniority_of("Vice President, Product Proposition - HSBC Life", group="bank")[0], 4.0)
        self.assertEqual(T.seniority_of("AVP, Risk & Controls, AML Operations, Team Lead", group="bank")[0], 3.0)
        self.assertEqual(T.seniority_of("Vice President, Vertical Strategy & Commercialization", group="us-tech")[0], 8.0)

    def test_cto_office_is_not_an_executive(self):
        self.assertNotEqual(T.seniority_of("Embedded Engineer [Office of the CTO]")[0], 8.5)

    def test_years(self):
        ys = [T.level_from_years(y) for y in range(0, 21)]
        self.assertEqual(ys, sorted(ys))                       # more required years never lowers the level
        self.assertEqual(T.level_from_years(0), 1.0)
        self.assertAlmostEqual(T.level_from_years(5), 3.2)
        self.assertLess(T.level_from_years(8), 4.0)            # "8+ years" is a strong Senior, not a Staff
        self.assertIsNone(T.level_from_years(None))

    def test_posting_level_order_of_evidence(self):
        self.assertEqual(T.posting_level("Staff Software Engineer", 8, 3)[:3], (4.0, "ic", "title"))
        lv, _track, how = T.posting_level("Staff Software Engineer", 3, 2)        # title and years disagree by 1.5+ levels
        self.assertEqual(how, "title+years")
        self.assertTrue(T.level_from_years(3) < lv < 4.0)                         # leans on the title, 2 to 1
        self.assertEqual(T.posting_level("Software Engineer, Payments", 5, 2)[2], "years")
        self.assertEqual(T.posting_level("Software Engineer, Payments", None, 2), (2.9, "ic", "ai-level"))
        self.assertEqual(T.posting_level("Software Engineer, Payments", None, None)[0], None)


class Metro(unittest.TestCase):
    def test_metro(self):
        self.assertEqual(T.us_metro("US-CA-Menlo Park ; US-WA-Bellevue"), "bay-area")
        self.assertEqual(T.us_metro("New York, NY"), "nyc")
        self.assertEqual(T.us_metro("Remote - USA"), "us-remote")
        self.assertEqual(T.us_metro("Chicago"), "us-other")


@unittest.skipIf(np is None, "numpy not installed")
class LevelMap(unittest.TestCase):
    def test_codes(self):
        self.assertTrue(LM.is_code("L5") and LM.is_code("IC4") and LM.is_code("Grade 10") and LM.is_code("2-1"))
        self.assertFalse(LM.is_code("Senior Software Engineer") or LM.is_code("SDE II"))
        self.assertEqual(LM.codes_of("SDE II", "L5"), ["L5"])
        self.assertEqual(LM.codes_of("Grade 10"), ["GRADE10"])
        self.assertEqual(LM.codes_of("2-1"), ["2-1"])
        self.assertEqual(LM.codes_of("Product Manager 1"), [])

    def test_name_anchor(self):
        fam = "software-engineer"
        self.assertEqual(LM.name_anchor("Senior Software Engineer", fam, False)[0], 3.0)
        self.assertEqual(LM.name_anchor("Staff Software Engineer", fam, False)[0], 4.0)
        self.assertEqual(LM.name_anchor("Senior Staff Software Engineer", fam, False)[0], 5.0)
        self.assertEqual(LM.name_anchor("Associate Software Engineer", fam, True)[0], 1.0)
        self.assertEqual(LM.name_anchor("Senior Engineering Manager", "software-engineering-manager", False)[0], 5.0)
        self.assertEqual(LM.name_anchor("Director", "product-manager", False)[0], 6.0)
        self.assertIsNone(LM.name_anchor("L5", fam, False))
        # "MTS" sits above Senior Engineer at AMD, but is the base engineer title at Salesforce
        self.assertEqual(LM.name_anchor("Senior MTS", fam, False)[0], 5.0)
        self.assertEqual(LM.name_anchor("Senior MTS", fam, False, mts_base=True)[0], 3.0)
        # "Senior" outweighs "Principal": the first means the same nearly everywhere, the second does not
        self.assertGreater(LM.name_anchor("Senior Software Engineer", fam, False)[1], LM.name_anchor("Principal Engineer", fam, False)[1])

    def test_solver_is_monotone_and_respects_anchors(self):
        # five rungs, "Senior" on the third, pay rising one usual step per rung
        anchors = [(2, 3.0, 3.0)]
        pts = [(i, 100000 * math.exp(0.3 * i)) for i in range(5)]
        s = LM._solve(5, anchors, LM._increments(pts, 0.3), [1.0] * 4, 1.0, 7.5)
        self.assertTrue(all(b > a for a, b in zip(s, s[1:])))
        self.assertAlmostEqual(s[2], 3.0, delta=0.15)
        self.assertAlmostEqual(s[4] - s[0], 4.0, delta=0.4)

    def test_pay_spacing_compresses_inflated_titles(self):
        # "Principal" right above "Senior" with a one-step pay rise must land near 4, not at 6
        names_anchor = [(0, 3.0, 3.0), (1, 6.0, 0.4)]
        pts = [(0, 200000.0), (1, 200000.0 * math.exp(0.3))]
        s = LM._solve(2, names_anchor, LM._increments(pts, 0.3), [1.0], 1.0, 7.5)
        self.assertLess(s[1], 4.8)

    def test_prior_steps(self):
        self.assertEqual(LM.prior_steps(["P5", "P6.1", "P6.2", "P7.1"], True), [1.0, 0.5, 1.0])


@unittest.skipIf(np is None, "numpy not installed")
class Numbers(unittest.TestCase):
    def test_pava(self):
        self.assertEqual(list(D.pava(np.array([1.0, 3.0, 2.0, 4.0]))), [1.0, 2.5, 2.5, 4.0])
        self.assertEqual(list(D.pava(np.array([1.0, 2.0, 3.0]))), [1.0, 2.0, 3.0])

    def test_ladder_lookup_round_trip(self):
        curve = (np.array([1.0, 2.0, 3.0, 4.0]), np.log(np.array([100.0, 130.0, 160.0, 200.0])), None, ["a", "b", "c", "d"])
        self.assertAlmostEqual(math.exp(D.Ladders.at(curve, 2.0)), 130.0)
        self.assertAlmostEqual(math.exp(D.Ladders.at(curve, 4.4)), 200.0)        # a little above the top: flat
        self.assertIsNone(D.Ladders.at(curve, 5.0))                              # far above: no estimate
        self.assertAlmostEqual(D.Ladders.level_of(curve, D.Ladders.at(curve, 2.5)), 2.5, places=4)
        self.assertIsNone(D.Ladders.level_of(curve, math.log(400.0)))

    def test_ridge_recovers_a_slope_and_resists_an_outlier(self):
        rng = np.random.default_rng(0)
        x = rng.uniform(-2, 2, 200)
        y = 0.5 + 0.3 * x + rng.normal(0, 0.02, 200)
        y[0] += 5.0                                                              # one wild point
        X = np.column_stack([np.ones(200), x])
        b = D.ridge(X, y, np.ones(200), np.zeros(2), huber=0.25)
        self.assertAlmostEqual(b[0], 0.5, delta=0.02)
        self.assertAlmostEqual(b[1], 0.3, delta=0.02)

    def test_shrinkage_pulls_a_one_cell_company_towards_zero(self):
        import pandas as pd
        df = pd.DataFrame({"company": ["a"] * 10 + ["b"], "company_group": ["g"] * 11, "family": ["software-engineer"] * 11,
                           "x": [0.0] * 11, "y": [0.0] * 10 + [0.6]})
        m = D.Additive(("company",), {"company": 1.0}).fit(df, "y", huber=None)
        c = m.coefs()
        self.assertGreater(c["company:b"] + c["intercept"], 0.1)
        self.assertLess(c["company:b"] + c["intercept"], 0.5)                    # 0.6 observed once is not taken at face value


if __name__ == "__main__":
    unittest.main()
