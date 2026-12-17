"""US region support: location detection, per-source scope, pay currency choice, SG-default filters."""
import unittest

from jobtracker import alerts
from jobtracker.sources import regions_of
from jobtracker.sources.ats import Ashby, Greenhouse, Lever, ashby_pay, greenhouse_pay, lever_pay
from jobtracker.sources.common import in_scope, loc, pick_salary


class CountryDetection(unittest.TestCase):
    def test_us_labels(self):
        for label in ("San Francisco, CA", "New York, NY", "Remote - US", "Seattle, WA; Austin, TX",
                      "Chicago, IL", "United States", "Remote (USA)", "Mountain View, California"):
            self.assertEqual(loc(label)["country"], "US", label)

    def test_not_us(self):
        for label, want in (("Singapore", "SG"), ("Mumbai, IN", None), ("CA - Toronto", "CA"), ("London, UK", "GB")):
            got = loc(label)["country"]
            if want is None:
                self.assertNotEqual(got, "US", label)
            else:
                self.assertEqual(got, want, label)


class Scope(unittest.TestCase):
    def test_default_is_singapore(self):
        us = [loc("San Francisco, CA")]
        self.assertFalse(in_scope(us))
        self.assertTrue(in_scope(us, ["SG", "US"]))
        self.assertTrue(in_scope([loc("Singapore")], ["SG", "US"]))
        self.assertFalse(in_scope([loc("London, UK")], ["SG", "US"]))

    def test_api_sources_declare_us(self):
        for src in (Greenhouse("x", "X", board="x"), Ashby("x", "X", org_slug="x"), Lever("x", "X", slug="x")):
            self.assertEqual(regions_of(src), ["SG", "US"])

    def test_greenhouse_prefilter(self):
        g = Greenhouse("x", "X", board="x")
        self.assertTrue(g._wanted("Singapore"))
        self.assertTrue(g._wanted("New York, NY"))
        self.assertFalse(g._wanted("Dublin, Ireland"))


class Pay(unittest.TestCase):
    def test_pick_by_location_currency(self):
        ranges = [(150000, 200000, "SGD", "year"), (180000, 240000, "USD", "year")]
        self.assertEqual(pick_salary(ranges, [loc("New York, NY")])[2], "USD")
        self.assertEqual(pick_salary(ranges, [loc("Singapore")])[2], "SGD")
        self.assertEqual(pick_salary(ranges, [loc("Singapore"), loc("New York, NY")])[2], "SGD")
        self.assertEqual(pick_salary(ranges, [loc("London, UK")])[2], "SGD")      # none matches: the first
        self.assertIsNone(pick_salary([], [loc("Singapore")]))

    def test_greenhouse_and_ashby(self):
        gh = {"pay_input_ranges": [{"min_cents": 15000000, "max_cents": 20000000, "currency_type": "USD"}]}
        self.assertEqual(greenhouse_pay(gh, [loc("Seattle, WA")])[1], (150000.0, 200000.0, "USD", "year"))
        ab = {"compensation": {"compensationTiers": [{"tierSummary": "$200K - $300K", "components": [
            {"compensationType": "Salary", "interval": "1 YEAR", "minValue": 200000, "maxValue": 300000,
             "currencyCode": "USD"}]}]}}
        self.assertEqual(ashby_pay(ab, [loc("San Francisco, CA")])[1], (200000, 300000, "USD", "year"))

    def test_lever(self):
        notes, sal = lever_pay({"salaryRange": {"min": 120000, "max": 160000, "currency": "USD",
                                                "interval": "per-year-salary"}})
        self.assertEqual(sal, (120000, 160000, "USD", "year"))
        self.assertIn("USD 120,000 - 160,000", notes)
        self.assertIsNone(lever_pay({})[1])

    def test_lever_country_field(self):
        r = Lever("x", "X", slug="x").parse_raw({"text": "Engineer", "id": "1", "country": "US",
                                                 "categories": {"location": "Remote"}, "hostedUrl": "https://x"})
        self.assertEqual(r["locations"][0]["country"], "US")


class FilterDefault(unittest.TestCase):
    def test_country_defaults_to_sg(self):
        self.assertEqual(alerts.decode_filters("")["country"], ["SG"])
        self.assertEqual(alerts.decode_filters("level=mid")["country"], ["SG"])
        self.assertEqual(alerts.decode_filters("country=*")["country"], [])
        self.assertEqual(alerts.decode_filters("country=US")["country"], ["US"])

    def test_round_trip(self):
        for q in ("", "country=*", "country=US", "country=SG,US&level=mid"):
            self.assertEqual(alerts.encode_filters(alerts.decode_filters(q)), q)


if __name__ == "__main__":
    unittest.main()
