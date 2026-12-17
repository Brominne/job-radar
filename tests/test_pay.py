"""Stated pay: what the text parser reads, whose pay a statement is (this posting's or another location's), sanity of
pay published as structured data, and what the list shows when a posting states another location's pay."""
import unittest

from jobtracker import alerts, textutil
from jobtracker.salary import estimate as E
from jobtracker.sources.common import loc, make_record, pay_country, stated_pay
from tests.test_salary_estimate import MODEL, job

SG, NY, HK = loc("Singapore"), loc("New York, NY"), loc("Hong Kong")


class Text(unittest.TestCase):
    def test_what_the_parser_reads(self):
        for text, want in (
            ("Annual base salary range (excluding bonus):\n$72,700—$72,700 SGD\n", (72700, 72700, "SGD", "year")),     # the code beats "$"
            ("Base Salary Range: S$85,800 - S$128,800 SGD gross", (85800, 128800, "SGD", "year")),
            ("The pay range for this role is $116,150 to $182,400 USD annually", (116150, 182400, "USD", "year")),
            ("Monthly base salary: SGD 9,000 – 10,000\n", (9000, 10000, "SGD", "month")),
            ("salary of S$8–10k per month", (8000, 10000, "SGD", "month")),
            # a not-pay word in the sentence before does not disqualify the range
            ("an annual bonus and equity grant.\nThe base salary range for the NYC-metro area is:  $134,000 -$164,000\n", (134000, 164000, "USD", "year")),
            ("within constrained compute/latency budgets.\nSalary Ranges:\n€45,000.00 - €84,000.00 (per annum)\n", (45000, 84000, "EUR", "year")),
            ("we expect a starting base salary between $144,000 and $211,200 Annual.", (144000, 211200, "USD", "year")),
            ("Competitive Compensation: $30/h-$40/h base salary+performance bonus.", (30, 40, "USD", "hour")),
            ("• Based in Colorado or Vermont : $29.42/hour - $36.78/hour.\n", (29, 36, "USD", "hour")),
            ("The minimum base salary for this role is $100,000 if located in New York.", (100000, 100000, "USD", "year")),
            ("US: $138000 - $200000 (USD) + bonus", (138000, 200000, "USD", "year")),
        ):
            self.assertEqual(textutil.parse_pay(text), want, text)

    def test_what_is_not_pay(self):
        for text in (
            "individuals who pay S$500,000 or more a year through CardUp and will be accountable",       # the clients pay
            "• Weekly stipend of 4,615 USD / 3,440 GBP\n• Funding for compute (~$15k/month) and other research expenses\n",
            "Compensation (published by the company)\n• Salary: SGD 1 - 1\n",                              # a placeholder
            "We raised $50M - $60M in funding and pay well",
            "Prize pool: $10,000 - $20,000 per year",
        ):
            self.assertIsNone(textutil.parse_pay(text), text)


class WhosePay(unittest.TestCase):
    NYC = "The minimum base salary for this role is $100,000 if located in New York. This role may be eligible for a bonus."

    def test_another_locations_pay_is_not_this_postings(self):
        self.assertIsNone(stated_pay(self.NYC, [SG]))
        self.assertIsNone(stated_pay(self.NYC, [SG, HK]))
        self.assertEqual(stated_pay(self.NYC, [SG, NY]), (100000, 100000, "USD", "year"))      # it has a New York opening
        self.assertEqual(stated_pay(self.NYC, [NY]), (100000, 100000, "USD", "year"))
        self.assertEqual(stated_pay(self.NYC, []), (100000, 100000, "USD", "year"))            # location unknown: as written

    def test_the_first_statement_that_applies(self):
        text = ("Compensation\n• For Portugal based hires: Estimated annual salary is between €66,000 - €91,000.\n"
                "• For Colorado based hires: Estimated annual salary of $168,000 - $231,000.\n")
        self.assertEqual(stated_pay(text, [loc("Austin, TX")]), (168000, 231000, "USD", "year"))
        self.assertIsNone(stated_pay(text.split("• For Colorado")[0], [loc("Austin, TX")]))

    def test_own_currency_is_never_skipped(self):
        text = "Monthly salary: S$6,000 - S$8,000; the role supports our Japan and Korea markets."
        self.assertEqual(stated_pay(text, [SG]), (6000, 8000, "SGD", "month"))

    def test_bare_dollar_next_to_the_postings_country(self):
        text = "For Canada based roles, we expect a starting base salary between $144,000 and $211,200 Annual."
        self.assertEqual(stated_pay(text, [loc("Toronto, Canada"), SG, NY])[2], "CAD")
        self.assertEqual(stated_pay("Salary for this Singapore role: $5,000 - $7,000 per month", [SG])[2], "SGD")
        self.assertEqual(stated_pay("Salary: $5,000 - $7,000 per month", [SG])[2], "USD")       # nothing says which dollar

    def test_pay_country(self):
        self.assertEqual(pay_country(["SG", "US"], "USD"), "US")
        self.assertEqual(pay_country("FR,SG", "EUR"), "FR")
        self.assertIsNone(pay_country(["SG", "US"], "SGD"))
        self.assertIsNone(pay_country(["SG"], "USD"))               # a Singapore-only posting that quotes dollars
        self.assertIsNone(pay_country(["HK", "SG"], "USD"))         # nobody's home currency: it covers both
        self.assertIsNone(pay_country(["US"], "USD"))               # not a Singapore posting
        self.assertIsNone(pay_country(["SG", "US"], None))


class Structured(unittest.TestCase):
    def rec(self, salary, notes=None, locations=(NY,)):
        r = make_record(title="Engineer", url="u", locations=list(locations), description_html="<p>Build things.</p>", notes_html=notes,
                        salary=salary)
        return r["salary_min"], r["salary_max"], r["salary_currency"], r["salary_period"]

    def test_hourly_rates_without_a_period(self):                   # Greenhouse publishes no period
        self.assertEqual(self.rec((54.0, 60.0, "USD", "year"), "<p>SF Bay Area Hourly Rate: USD 54 - 60</p>"), (54.0, 60.0, "USD", "hour"))
        self.assertEqual(self.rec((60.0, 60.0, "USD", "year")), (60.0, 60.0, "USD", "hour"))

    def test_amounts_typed_in_thousands(self):
        self.assertEqual(self.rec((200, 330, "USD", "year"), "<p>$200 – $330 • Offers Bonus</p>"), (200000, 330000, "USD", "year"))
        self.assertEqual(self.rec((170.4, 255.6, "USD", "year"), "<p>Local Pay Range: USD 170 - 256</p>"), (170400, 255600, "USD", "year"))

    def test_placeholders(self):
        self.assertEqual(self.rec((0.01, 0.01, "USD", "year")), (None, None, None, None))
        self.assertEqual(self.rec((1, 1, "SGD", "hour"), "<p>Salary: SGD 1 - 1</p>", (SG,)), (None, None, None, None))

    def test_ordinary_ranges_are_untouched(self):
        self.assertEqual(self.rec((150000.0, 200000.0, "USD", "year")), (150000.0, 200000.0, "USD", "year"))
        self.assertEqual(self.rec((12, 13, "SGD", "hour"), None, (SG,)), (12, 13, "SGD", "hour"))


class Shown(unittest.TestCase):
    US_PAY = dict(salary_min=200000, salary_max=300000, salary_currency="USD", salary_period="year")

    def test_estimate_despite_another_locations_pay(self):
        j = job(countries=["SG", "US"], **self.US_PAY)
        self.assertEqual(E.stated_elsewhere(j), "US")
        self.assertEqual(E.explain(j, MODEL)[0]["tier"], "1")
        self.assertEqual(E.explain(job(**self.US_PAY), MODEL)[1], "stated")           # Singapore only: that is its pay
        self.assertEqual(E.explain(job(countries=["SG", "US"], salary_max=120000, salary_currency="SGD"), MODEL)[1], "stated")
        items = [j, job()]
        E.attach(items, MODEL)
        self.assertEqual([i["pay_elsewhere"] for i in items], ["US", None])

    def test_list_shows_the_estimate_first(self):
        j = job(countries=["SG", "US"], **self.US_PAY)
        E.attach([j], MODEL)
        s = alerts.eff_salary(j)
        self.assertEqual((s["basis"], s["cur"]), ("est", "SGD"))
        nodata = job("nobody", countries=["SG", "US"], **self.US_PAY)                 # no estimate: the stated pay, with its country
        E.attach([nodata], MODEL)
        s = alerts.eff_salary(nodata)
        self.assertEqual((s["basis"], s["cur"], s["where"]), ("stated", "USD", "US"))
        self.assertIn("美国", alerts.salary_text(s))
        here = job(**self.US_PAY)
        E.attach([here], MODEL)
        self.assertNotIn("where", alerts.eff_salary(here))


if __name__ == "__main__":
    unittest.main()
