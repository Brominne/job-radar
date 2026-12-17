"""The salary estimate: which source prices a posting, scope, level handling, and the pay shown in the list."""
import json
import math
import os
import tempfile
import unittest
from pathlib import Path

from jobtracker import alerts
from jobtracker.salary import estimate as E
from jobtracker.salary import taxonomy as T

LN = math.log
RATIO = {"intercept": LN(0.6), "slope_below_senior": 0.0, "extra_slope_above_senior": 0.0,
         "family": {}, "group": {}, "company": {}}
MODEL = {
    "fx_usd_sgd": 1.2,
    "ladders": {
        "acme|software-engineer|sg": [[1.0, LN(60000)], [2.0, LN(80000)], [3.0, LN(100000)], [4.0, LN(140000)]],
        "acme|software-engineer|us": [[1.0, LN(120000)], [3.0, LN(200000)]],
        "usco|software-engineer|us": [[2.0, LN(150000)], [3.0, LN(200000)], [4.0, LN(250000)]],
        "newco|software-engineer|us": [[3.0, LN(200000)]],
    },
    "ratio": {"with_company": dict(RATIO, company={"usco": LN(1.25)}), "without_company": dict(RATIO)},
    "posting": {"intercept": LN(180000), "slope_below_senior": 0.2, "extra_slope_above_senior": 0.0,
                "family": {"product-manager": 0.0}, "company": {"postco": 0.0}},
    "family": {"product-manager": LN(0.9), "software-engineering-manager": 0.0},
    "groups": {},
    "error": {"1": 0.10, "2a": 0.15, "2b": 0.20, "3": 0.25, "4": 0.20},
    "level_error": {"title": 0.0, "title+years": 0.05, "ai": 0.05, "years": 0.07, "ai-scope": 0.07, "ai-level": 0.10},
}


def job(source="acme", title="Senior Software Engineer", **kw):
    j = {"source": source, "title": title, "countries": ["SG"], "salary_max": None, "min_years": None, "level": None,
         "employment_type": None, "ai": None}
    j.update(kw)
    return j


class Tiers(unittest.TestCase):
    def test_own_singapore_ladder(self):
        e = E.estimate(job(), MODEL)
        self.assertEqual(e["tier"], "1")
        self.assertEqual(e["mid"], 10000)                       # 100,000 USD x 1.2 / 12
        self.assertEqual((e["min"], e["max"]), (9100, 11000))   # +-10 %
        self.assertEqual((e["cur"], e["per"]), ("SGD", "month"))
        self.assertIn("±10%", e["why"])

    def test_us_ladder_times_the_companys_own_ratio(self):
        e = E.estimate(job("usco"), MODEL)
        self.assertEqual(e["tier"], "2a")
        self.assertEqual(e["mid"], 15000)                       # 200,000 x 0.6 x 1.25 x 1.2 / 12
        self.assertIn("0.75", e["why"])

    def test_us_ladder_times_the_group_ratio(self):
        e = E.estimate(job("newco"), MODEL)
        self.assertEqual(e["tier"], "2b")
        self.assertEqual(e["mid"], 12000)

    def test_posted_pay_curve(self):
        e = E.estimate(job("postco"), MODEL)
        self.assertEqual(e["tier"], "3")
        self.assertEqual(e["mid"], 10800)                       # 180,000 x 0.6 x 1.2 / 12
        self.assertIn("仅供参考", e["why"])

    def test_family_coefficient_on_the_software_ladder(self):
        e = E.estimate(job(title="Senior Product Manager"), MODEL)
        self.assertEqual(e["tier"], "4")
        self.assertEqual(e["mid"], 9000)                        # the software ladder x 0.9

    def test_interpolates_between_rungs_and_refuses_far_outside(self):
        self.assertEqual(E.estimate(job(title="Software Engineer", min_years=3), MODEL)["tier"], "1")
        self.assertEqual(E.explain(job(title="Distinguished Engineer"), MODEL), (None, "out-of-range"))


class Scope(unittest.TestCase):
    def test_reasons(self):
        self.assertEqual(E.explain(job(salary_max=9000), MODEL)[1], "stated")
        self.assertEqual(E.explain(job(countries=["US"]), MODEL)[1], "not-sg")
        self.assertEqual(E.explain(job(title="Software Engineer Intern"), MODEL)[1], "intern-contract")
        self.assertEqual(E.explain(job(employment_type="contract"), MODEL)[1], "intern-contract")
        self.assertEqual(E.explain(job(title="Senior Account Executive"), MODEL)[1], "out-of-scope")
        self.assertEqual(E.explain(job(title="Senior Solutions Architect"), MODEL)[1], "out-of-scope")
        self.assertEqual(E.explain(job(title="Senior Recruiter"), MODEL)[1], "out-of-scope")
        self.assertEqual(E.explain(job(title="Software Engineer"), MODEL)[1], "no-level")
        self.assertEqual(E.explain(job("nobody"), MODEL)[1], "no-data")
        self.assertIsNone(E.model("no-such-file.json"))
        self.assertEqual(E.explain(job(), {}), (None, "no-model"))

    def test_contracts_named_in_the_title(self):
        for title in ("System Interaction Engineer (2 Years Contract, Renewable)", "AI Training Data Engineer (Contract)",
                      "Software Engineer - Contract", "Data Engineer, 12-month contract"):
            self.assertEqual(E.explain(job(title=title, employment_type="full_time"), MODEL)[1], "intern-contract", title)
        self.assertIsNotNone(E.estimate(job(title="Senior Smart Contract Engineer"), MODEL))

    def test_technicians_and_executives_are_not_estimated(self):
        self.assertEqual(E.explain(job(title="Senior Equipment Technician"), MODEL)[1], "out-of-scope")
        self.assertEqual(E.explain(job(title="Vice President, Engineering"), MODEL)[1], "out-of-range")
        self.assertEqual(E.explain(job("postco", title="Distinguished Engineer"), MODEL)[1], "out-of-range")   # the posted curve stops at 6

    def test_countries_as_text(self):
        self.assertIsNotNone(E.estimate(job(countries="US,SG"), MODEL))

    def test_scope_is_fixed_pay_technical_families(self):
        for f in ("sales", "solution-architect", "customer-success", "operations", "finance", "marketing"):
            self.assertNotIn(f, T.ESTIMATE_FAMILIES)
        self.assertEqual(T.pay_family("software-engineer", "mgmt"), "software-engineering-manager")
        self.assertEqual(T.pay_family("product-manager", "mgmt"), "product-manager")


class Levels(unittest.TestCase):
    def test_ai_family_wins_over_the_title_rules(self):
        # the title looks like engineering to the keyword rules; the review says it is a sales role
        j = job(title="Senior Engineer, Partner Solutions", ai={"job_family": "sales", "track": "ic", "std_level": 3})
        self.assertEqual(E.explain(j, MODEL)[1], "out-of-scope")

    def test_title_word_stays_with_the_rules(self):
        e = E.estimate(job(ai={"job_family": "software-engineer", "track": "ic", "std_level": 4}), MODEL)
        self.assertEqual((e["level"], e["level_how"]), (3.0, "title"))

    def test_ai_level_replaces_the_years_formula(self):
        j = job(title="Software Engineer", min_years=8, ai={"job_family": "software-engineer", "track": "ic", "std_level": 3})
        e = E.estimate(j, MODEL)
        self.assertEqual((e["level"], e["level_how"]), (3.0, "ai"))

    def test_scope_only_level_spans_two_levels(self):
        j = job(title="Software Engineer", ai={"job_family": "software-engineer", "track": "ic", "std_level": 2})
        e = E.estimate(j, MODEL)
        self.assertEqual(e["level_how"], "ai-scope")
        self.assertEqual(e["level"], 2.5)
        self.assertLess(e["min"], 80000 * 1.2 / 12)             # below the level-2 pay
        self.assertGreater(e["max"], 100000 * 1.2 / 12)         # above the level-3 pay

    def test_two_level_title_spans_both(self):
        e = E.estimate(job(title="Senior/Staff Software Engineer"), MODEL)
        self.assertEqual(e["level"], 3.5)
        self.assertEqual(e["min"], 9100)                        # level 3 less 10 %
        self.assertEqual(e["max"], 15400)                       # level 4 plus 10 %

    def test_engineering_manager_uses_the_family_coefficient(self):
        j = job(title="Engineering Manager, Payments")
        e = E.estimate(j, MODEL)
        self.assertEqual((e["family"], e["tier"], e["level"]), ("software-engineering-manager", "4", 4.0))


class ListLayer(unittest.TestCase):
    def test_stated_pay_wins(self):
        j = {"salary_min": 8000, "salary_max": 10000, "salary_currency": "SGD", "salary_period": "month",
             "est": {"min": 1, "max": 2, "cur": "SGD", "per": "month"}}
        self.assertEqual(alerts.eff_salary(j)["basis"], "stated")

    def test_ai_stated_pay_is_kept_but_its_estimates_are_not(self):
        ai_stated = {"ai": {"salary": {"basis": "stated", "min": 5000, "max": 7000, "currency": "SGD", "period": "month"}}}
        self.assertEqual(alerts.eff_salary(ai_stated)["basis"], "stated")
        ai_est = {"ai": {"salary": {"basis": "estimated", "min": 5000, "max": 7000, "currency": "SGD", "period": "month"}}}
        self.assertIsNone(alerts.eff_salary(ai_est))

    def test_model_estimate(self):
        j = {"est": {"min": 9100, "max": 11000, "cur": "SGD", "per": "month", "tier": "1", "why": "x"}}
        s = alerts.eff_salary(j)
        self.assertEqual((s["basis"], s["min"], s["max"], s["tier"]), ("est", 9100, 11000, "1"))
        self.assertTrue(alerts.salary_text(s).endswith("（估）"))


class ManagerTitles(unittest.TestCase):
    def test_manager_ladder(self):
        for title, want in (("Senior Software Engineering Manager, Security Engineering", 5.0), ("Software Engineering Manager II - Transaction Platform", 4.5),
                            ("Engineering Manager, Payments", 4.0), ("Senior Engineering Manager - Fraud", 5.0), ("Director of Engineering", 6.0),
                            ("Head of Engineering, Payments Platform", 6.5), ("Senior Manager, Sanctions Regulatory Analysis", 5.0),
                            ("Principal Software Engineering Manager", 6.0), ("Engineering Manager I, Risk", 4.0),
                            ("Assistant Manager, Data Engineering", 2.5), ("Manager, Software Engineering", 4.0)):
            lv, track, _how = T.seniority_of(title)
            self.assertEqual((lv, track), (want, "mgmt"), title)

    def test_product_and_project_managers_are_not_engineering_managers(self):
        for title, fam in (("Senior Product Manager, Software Ecosystem", "product-manager"), ("Sr. Product Manager, Data Engineering", "product-manager")):
            self.assertEqual(T.family_of(title), fam, title)
            self.assertEqual(T.seniority_of(title)[:2], (3.0, "ic"), title)
        self.assertNotEqual(T.family_of("Project Manager, Engineering Infra - MRE (2027 Graduate)"), "software-engineering-manager")
        self.assertEqual(T.seniority_of("Project Manager, Engineering Infra - MRE (2027 Graduate)")[0], 1.0)
        for title in ("Manager, Site Reliability Engineering (Auth0)", "Director of AI Engineering", "Sr. Manager, Engineering - Search",
                      "Senior Director, Security Engineering (PSIRT)", "Engineering Manager, Payments"):
            self.assertEqual(T.family_of(title), "software-engineering-manager", title)

    def test_ic_titles_keep_their_level(self):
        for title, want in (("Senior Product Manager, GTPN", 3.0), ("Senior Software Engineer", 3.0), ("Product Manager II, Growth", 2.0)):
            lv, track, _how = T.seniority_of(title)
            self.assertEqual((lv, track), (want, "ic"), title)


class WebTables(unittest.TestCase):
    WEB = {"version": "2026-12-06", "ladders": {"bankco|software-engineer": [[2.0, LN(60000)], [3.0, LN(80000)], [4.0, LN(110000)]],
                                                "acme|software-engineer": [[3.0, LN(1)]]}}

    def model(self):
        return E.with_web(json.loads(json.dumps(MODEL)), self.WEB)

    def test_a_distilled_table_prices_what_nothing_else_does(self):
        e = E.estimate(job("bankco"), self.model())
        self.assertEqual((e["tier"], e["mid"]), ("5", 8000))                    # 80,000 x 1.2 / 12
        self.assertEqual((e["min"], e["max"]), (6700, 9600))                    # +-20 %
        self.assertIn("2026-12-06", e["why"])
        self.assertIn("仅供参考", e["why"])
        self.assertEqual(E.explain(job("bankco", "Distinguished Engineer"), self.model())[1], "out-of-range")   # off the table

    def test_a_two_level_range_stays_on_one_source(self):
        m = E.with_web(json.loads(json.dumps(MODEL)), {"ladders": {"newco|software-engineer": [[3.0, LN(200000)], [4.0, LN(900000)]]}})
        e = E.estimate(job("newco", "Software Engineer", ai={"std_level": 3}), m)       # scope-only level: spans 3 to 4
        self.assertEqual(e["tier"], "2b")
        self.assertLess(e["max"], 20000)                                                # not stretched to the web table's level 4

    def test_real_data_comes_first(self):
        self.assertEqual(E.estimate(job(), self.model())["tier"], "1")
        self.assertEqual(E.explain(job("bankco"), E.with_web(json.loads(json.dumps(MODEL)), None))[1], "no-data")

    def test_web_json_is_read_next_to_the_model(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "model.json").write_text(json.dumps(MODEL), encoding="utf-8")
            self.assertIsNone(E.estimate(job("bankco"), E.model(Path(d) / "model.json")))
            (Path(d) / "web.json").write_text(json.dumps(self.WEB), encoding="utf-8")
            self.assertEqual(E.estimate(job("bankco"), E.model(Path(d) / "model.json"))["tier"], "5")
            (Path(d) / "web.json").write_text("{broken", encoding="utf-8")        # never takes the model down
            os.utime(Path(d) / "web.json", (1, 1))
            self.assertEqual(E.estimate(job(), E.model(Path(d) / "model.json"))["tier"], "1")
        E.model()                                                                # back on the real files


class BankRanks(unittest.TestCase):
    def test_abbreviated_ranks(self):
        for title, want in (("Assistant VP, UAT Testing (Retail Banking)", 3.0), ("First VP, Infrastructure Security Engineering Lead", 5.0),
                            ("Senior VP, Head of Platform Engineering", 5.0), ("VP, Cloud Security Lead", 4.0),
                            ("AVP, Cloud Engineer", 3.0), ("VP / AVP, AI Platform Specialist", 3.0)):
            self.assertEqual(T.seniority_of(title, group="bank")[0], want, title)


class FamilyFilter(unittest.TestCase):
    def test_decode_keeps_known_families(self):
        f = alerts.decode_filters("family=software-engineer,bogus,none&status=all")
        self.assertEqual(f["family"], ["software-engineer", "none"])
        self.assertIn("family=software-engineer,none", alerts.encode_filters(f))

    def test_prep_and_match(self):
        def item(i, ai):
            return alerts.prep({"id": i, "title": "x", "status": "open", "countries": ["SG"], "tags": "", "ai": ai,
                                "review_status": "verified" if ai else None})
        jobs = [item(1, {"job_family": "software-engineer"}), item(2, {"job_family": "sales"}), item(3, None),
                item(4, {"job_family": "not-a-family"})]
        self.assertEqual([j["_fam"] for j in jobs], ["software-engineer", "sales", "none", "none"])
        got = lambda q: [j["id"] for j in alerts.match(jobs, alerts.decode_filters(q), None)]   # noqa: E731
        self.assertEqual(got("family=software-engineer"), [1])
        self.assertEqual(got("family=sales,none"), [2, 3, 4])
        self.assertEqual(got(""), [1, 2, 3, 4])


if __name__ == "__main__":
    unittest.main()
