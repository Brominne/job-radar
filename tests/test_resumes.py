"""Resume matching: only technical roles are matched, and new postings are picked up by the runner's passes."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobtracker import config, resumes
from jobtracker.match import runner


def make_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(resumes.SCHEMA)
    conn.executescript("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT);"
                       "CREATE TABLE derived_fields (job_id INTEGER, field TEXT, value TEXT, PRIMARY KEY (job_id, field));")
    fams = {1: "software-engineer", 2: "data-scientist", 3: "sales", 4: "solution-architect", 5: "operations"}
    for jid, fam in fams.items():
        conn.execute("INSERT INTO jobs VALUES (?, 'open')", (jid,))
        conn.execute("INSERT INTO derived_fields VALUES (?, 'job_family', ?)", (jid, json.dumps(fam)))
    conn.execute("INSERT INTO jobs VALUES (6, 'open')")                     # not classified yet: no job_family
    conn.execute("INSERT INTO resumes (id, name, uploaded_at, status, prefs) VALUES (1, 'r', 'x', 'ready', ?)",
                 (json.dumps({"target_families": ["software-engineer"]}),))
    for jid in (1, 2, 3, 4, 5, 6):
        conn.execute("INSERT INTO resume_matches (resume_id, job_id, fit) VALUES (1, ?, 'excluded')", (jid,))
    conn.commit()
    return conn


class Scope(unittest.TestCase):
    def test_tech_plus_targets(self):
        self.assertEqual(resumes.scope_families({}), list(resumes.TECH_FAMILIES))
        s = resumes.scope_families({"target_families": ["software-engineer", "solution-architect"]})
        self.assertEqual(s[-1], "solution-architect")
        self.assertEqual(len(s), len(resumes.TECH_FAMILIES) + 1)
        self.assertNotIn("sales", s)

    def test_prune_drops_non_tech_only(self):
        conn = make_db()
        self.assertEqual(resumes.prune_matches(conn, 1), 3)                  # sales, solution-architect, operations
        left = {r[0] for r in conn.execute("SELECT job_id FROM resume_matches")}
        self.assertEqual(left, {1, 2, 6})                                    # unclassified postings stay
        before = conn.total_changes
        self.assertEqual(resumes.prune_matches(conn, 1), 0)
        self.assertEqual(conn.total_changes, before)                         # nothing to drop: no write

    def test_target_family_outside_tech_is_kept(self):
        conn = make_db()
        conn.execute("UPDATE resumes SET prefs = ? WHERE id = 1", (json.dumps({"target_families": ["solution-architect"]}),))
        self.assertEqual(resumes.prune_matches(conn, 1), 2)
        self.assertIn(4, {r[0] for r in conn.execute("SELECT job_id FROM resume_matches")})

    def test_list_family(self):
        conn = make_db()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(config, "DATA_DIR", Path(d)):
            it = resumes.get_resume(conn, 1)
            self.assertEqual(it["list_family"], "")                          # the list's default = technical
            conn.execute("UPDATE resumes SET prefs = ? WHERE id = 1", (json.dumps({"target_families": ["solution-architect"]}),))
            it = resumes.get_resume(conn, 1)
            self.assertTrue(it["list_family"].endswith(",solution-architect"))
            conn.close()


class FakeRemote:
    def __init__(self, have):
        self.have, self.calls, self.statuses = have, [], []

    def pending(self):
        return [{"id": 1, "status": "ready", "profile": {"std_level": 2}, "prefs": {"target_families": ["software-engineer"]}}]

    def call(self, args, stdin=""):
        self.calls.append(args[0])
        if args[0] == "prune-matches":
            return {"deleted": 0}
        if args[0] == "matched-ids":
            return sorted(self.have)
        raise AssertionError(args)

    def status(self, rid, status, progress=None, error=""):
        self.statuses.append((status, progress))


class RunnerPass(unittest.TestCase):
    def test_new_tech_postings_only(self):
        jobs = [{"job_id": 1, "family": "software-engineer"}, {"job_id": 2, "family": "data-scientist"},
                {"job_id": 3, "family": "sales"}, {"job_id": 4, "family": "software-engineer"}]
        remote, judged = FakeRemote(have={1}), []
        with mock.patch.object(runner, "load_jobs", return_value=jobs), \
                mock.patch.object(runner, "snapshot", return_value=None), \
                mock.patch.object(runner, "_take_lock", return_value=True), \
                mock.patch.object(runner, "ollama", return_value=""), \
                mock.patch.object(runner, "unload"), \
                mock.patch.object(runner, "LOCK_FILE", Path(tempfile.gettempdir()) / "jt-test-no-lock"), \
                mock.patch.object(runner, "match", side_effect=lambda rm, r, todo: judged.extend(j["job_id"] for j in todo)):
            self.assertTrue(runner.run_pass(remote))
        self.assertEqual(judged, [2, 4])                                     # the sales posting is not matched
        self.assertEqual(remote.calls[:2], ["prune-matches", "matched-ids"])
        status, prog = remote.statuses[-1]
        self.assertEqual((status, prog["added"]), ("ready", 2))


if __name__ == "__main__":
    unittest.main()
