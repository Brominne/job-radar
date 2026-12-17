"""Snapshot two real stored postings per source into tests/fixtures/<source>.json.

    python tests/make_fixtures.py [path/to/jobs.db]

Each fixture holds the source's raw record and the parser's current output for the
fields under test. Re-run only after a deliberate parser change, then review the diff.
No network: everything comes from raw data already in the database.
"""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jobtracker.sources import get_source  # noqa: E402

FIELDS = ["title", "org", "url", "locations_text", "level", "min_years", "degree", "posted_at", "posted_at_basis",
          "requisition_id", "employment_type", "workplace_type", "salary_min", "salary_max", "salary_currency",
          "salary_period", "tags"]
OUT = Path(__file__).resolve().parent / "fixtures"


def main(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    OUT.mkdir(exist_ok=True)
    for (key,) in conn.execute("SELECT key FROM sources ORDER BY key"):
        src = get_source(key)
        rows = conn.execute("SELECT j.* FROM jobs j JOIN sources s ON s.id=j.source_id WHERE s.key=? AND j.raw IS NOT "
                            "NULL AND j.fetched_at IS NOT NULL ORDER BY length(j.raw) DESC LIMIT 2", (key,)).fetchall()
        cases = []
        for r in rows:
            raw = json.loads(r["raw"])
            if key == "grab" and "description" not in raw:
                raw["description"] = r["about"]
            d = src.parse_raw(raw, r["url"])
            cases.append({"external_id": r["external_id"], "url": r["url"], "raw": raw,
                          "expected": {f: d.get(f) for f in FIELDS}})
        (OUT / f"{key}.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{key}: {len(cases)} cases")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "data" / "jobs.db"))
