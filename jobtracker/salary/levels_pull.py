"""Top up data/levels.db from Levels.fyi: the companies the full pull of 2026-12-02 missed or matched without pay data.

    python3 -m jobtracker.salary.levels_pull [--budget 400] [--wait-until 2027-01-01] [--dry-run] [--force]

Runs on the primary (job-tracker-levels.timer, daily). It does nothing once data/levels-topup.done exists, before
--wait-until, or while Levels.fyi answers that the account's free monthly quota is used up (one request to find out).

What it asks for, most Singapore postings first, and never more than --budget requests in a run:
  1. companies with open Singapore postings and no Levels.fyi company yet: search-companies by name;
  2. their job-family ladders (get-company-levels, 5 companies a request);
  3. pay by company level in Singapore and the US (get-salaries-by-company-level) - for companies with a ladder, and,
     probed first with software engineering in Singapore only, for companies Levels.fyi lists without a ladder (the
     full pull never asked for those: OCBC, UOB, Razer, HP, HPE, Airwallex ...).
Rows go into the tables of the full pull (levels_companies, levels_ladders, levels_salary_aggregates). Progress is kept
in data/levels-topup.json, so a run stopped by the quota resumes where it stopped. Nothing to rebuild afterwards: the
estimate reads levels.db itself (jobtracker.salary.levels_ref), on the standby too (deploy/standby-sync.sh).

Access: the OAuth record of the Levels.fyi MCP connection (JT_LEVELS_OAUTH, default ~/.gemini/config/levels-fyi-oauth.json);
the access token is refreshed with its refresh token when it has expired, and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from .. import config

MCP_URL = "https://mcp.levels.fyi/"
TOKEN_URL = "https://mcp.levels.fyi/token"
OAUTH_PATH = Path(os.environ.get("JT_LEVELS_OAUTH", Path.home() / ".gemini" / "config" / "levels-fyi-oauth.json"))
FAMILIES = ["software-engineer", "software-engineering-manager", "data-scientist", "product-manager", "product-designer",
            "hardware-engineer", "technical-program-manager", "data-analyst", "solution-architect", "sales"]
LOCATIONS = ["singapore", "united-states"]
GAP_S = 1.3                       # about 46 requests a minute (the full pull ran at 48)
QUOTA = re.compile(r"monthly rate limit|paid access", re.I)
REPORT_URL = os.environ.get("TASK_REPORT_URL", "http://127.0.0.1:8090/api/report")


class QuotaUsedUp(Exception):
    pass


DDL = """
CREATE TABLE IF NOT EXISTS levels_companies (company_slug TEXT PRIMARY KEY, name TEXT NOT NULL, source_keys_json TEXT NOT NULL DEFAULT '[]',
  icon TEXT NOT NULL DEFAULT '', raw_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS levels_ladders (company_slug TEXT NOT NULL, job_family_slug TEXT NOT NULL, level_name TEXT NOT NULL,
  level_order INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, PRIMARY KEY (company_slug, job_family_slug, level_name));
CREATE TABLE IF NOT EXISTS levels_salary_aggregates (company_slug TEXT NOT NULL, job_family_slug TEXT NOT NULL, location_slug TEXT NOT NULL,
  level_name TEXT NOT NULL, secondary_level_name TEXT NOT NULL DEFAULT '', median_tc REAL, avg_tc REAL, p10_tc REAL, p90_tc REAL,
  avg_base REAL, avg_stock REAL, avg_bonus REAL, currency TEXT NOT NULL DEFAULT 'USD', updated_at TEXT NOT NULL,
  PRIMARY KEY (company_slug, job_family_slug, location_slug, level_name));
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def query_name(name: str) -> str:
    s = re.sub(r"（.*?）|\(.*?\)", " ", name or "").split("/")[0].strip()
    return re.sub(r"[^\x00-\x7F]+", " ", s).strip() or s


class Client:
    """Levels.fyi MCP over HTTP with the stored OAuth record: pacing, token refresh, 429/5xx backoff."""

    def __init__(self, oauth_path: Path = OAUTH_PATH, budget: int = 400):
        self.path = Path(oauth_path)
        self.rec = json.loads(self.path.read_text(encoding="utf-8"))
        self.budget, self.used, self._last, self._id = budget, 0, 0.0, 0

    def _token(self) -> str:
        tok = self.rec.get("token") or {}
        if tok.get("expires_at") and time.time() >= float(tok["expires_at"]) - 300:
            self.refresh()
        return self.rec["token"]["access_token"]

    def refresh(self) -> None:
        tok = self.rec.get("token") or {}
        form = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": self.rec["client_id"]}
        if self.rec.get("client_secret"):
            form["client_secret"] = self.rec["client_secret"]
        req = urllib.request.Request(self.rec.get("token_endpoint") or TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            new = json.loads(r.read().decode())
        now = int(time.time())
        self.rec["token"] = {"access_token": new["access_token"], "refresh_token": new.get("refresh_token") or tok["refresh_token"],
                             "token_type": new.get("token_type") or "Bearer", "expires_in": new.get("expires_in"),
                             "expires_at": now + int(new["expires_in"]) if new.get("expires_in") else None,
                             "scope": new.get("scope") or tok.get("scope"), "obtained_at": now}
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.rec, f, indent=2)

    def tool(self, name: str, args: dict):
        """-> parsed result (dict / list / str). Raises QuotaUsedUp when the account's quota is used up."""
        if self.used >= self.budget:
            raise QuotaUsedUp(f"run budget of {self.budget} requests reached")
        refreshed = False
        for attempt in range(4):
            wait = self._last + GAP_S - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.used += 1
            self._id += 1
            body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                               "params": {"name": name, "arguments": args}}).encode()
            req = urllib.request.Request(MCP_URL, data=body, method="POST", headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer " + self._token()})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    raw = r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")[:300]
                if e.code == 401 and not refreshed:
                    refreshed = True
                    self.refresh()
                    continue
                if QUOTA.search(text):
                    raise QuotaUsedUp(text)
                if (e.code == 429 or e.code >= 500) and attempt < 3:
                    ra = e.headers.get("Retry-After")
                    time.sleep(int(ra) if ra and ra.isdigit() else (15, 30, 60)[attempt])
                    continue
                raise RuntimeError(f"{name}: HTTP {e.code} {text}")
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < 3:
                    time.sleep((15, 30, 60)[attempt])
                    continue
                raise RuntimeError(f"{name}: {e}")
            msg = None
            for line in raw.splitlines():
                if line.startswith("data:"):
                    try:
                        msg = json.loads(line[5:].strip())
                        break
                    except ValueError:
                        pass
            msg = msg if msg is not None else json.loads(raw)
            if "error" in msg:
                if QUOTA.search(str(msg["error"])):
                    raise QuotaUsedUp(str(msg["error"]))
                raise RuntimeError(f"{name}: {msg['error']}")
            res = msg.get("result") or {}
            txt = "".join(c.get("text", "") for c in res.get("content") or [] if isinstance(c, dict))
            if QUOTA.search(txt[:300]):
                raise QuotaUsedUp(txt[:200])
            if res.get("isError"):
                raise RuntimeError(f"{name}: {txt[:300]}")
            try:
                return json.loads(txt)
            except ValueError:
                return txt
        raise RuntimeError(f"{name}: no answer after retries")


class TopUp:
    def __init__(self, client, levels_db: Path, jobs_db: Path, state_path: Path, dry_run: bool = False, log=print):
        self.c, self.dry, self.log = client, dry_run, log
        self.L = sqlite3.connect(str(levels_db), timeout=15)
        self.L.row_factory = sqlite3.Row
        self.J = sqlite3.connect(f"file:{Path(jobs_db).as_posix()}?mode=ro", uri=True, timeout=15)
        self.state_path = Path(state_path)
        self.st = json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path.exists() else {"done": [], "found": {}}
        self.added = {"companies": 0, "ladder_levels": 0, "pay_rows": 0}
        self.L.executescript(DDL)                               # the tables of the full pull, in case this runs first

    def close(self) -> None:
        self.L.close()
        self.J.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- state
    def done(self, key: str) -> bool:
        return key in self.st["done"]

    def mark(self, key: str) -> None:
        self.st["done"].append(key)
        if not self.dry:
            self.state_path.write_text(json.dumps(self.st, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---- what to ask for
    def targets(self):
        """-> (sources without a Levels company, [(key, name, SG open)]), (slugs without pay data, {slug: SG open})."""
        sg = dict(self.J.execute("SELECT s.key, COUNT(DISTINCT j.id) FROM jobs j JOIN sources s ON s.id = j.source_id "
                                 "JOIN job_locations l ON l.job_id = j.id WHERE j.status = 'open' AND l.country = 'SG' GROUP BY s.key"))
        names = dict(self.J.execute("SELECT key, name FROM sources"))
        slug_keys = {r[0]: json.loads(r[1]) for r in self.L.execute("SELECT company_slug, source_keys_json FROM levels_companies")}
        by_key = {}
        for slug, keys in slug_keys.items():
            for k in keys:
                by_key.setdefault(k, []).append(slug)
        with_pay = {r[0] for r in self.L.execute("SELECT DISTINCT company_slug FROM levels_salary_aggregates")}
        unmatched = sorted(((k, names[k], sg.get(k, 0)) for k in names if not by_key.get(k) and sg.get(k, 0) > 0),
                           key=lambda x: -x[2])
        nopay = {}
        for k, slugs in by_key.items():
            if sg.get(k, 0) > 0 and not any(s in with_pay for s in slugs):      # TikTok's pay is under "bytedance": skipped
                for s in slugs:
                    nopay[s] = max(nopay.get(s, 0), sg.get(k, 0))
        return unmatched, nopay

    # ---- writes
    def save_company(self, slug: str, name: str, key: str, meta: dict) -> None:
        row = self.L.execute("SELECT source_keys_json FROM levels_companies WHERE company_slug = ?", (slug,)).fetchone()
        keys = sorted(set(json.loads(row[0]) if row else []) | {key})
        if not self.dry:
            self.L.execute("INSERT INTO levels_companies (company_slug, name, source_keys_json, icon, raw_json, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(company_slug) DO UPDATE SET source_keys_json = excluded.source_keys_json, "
                           "updated_at = excluded.updated_at",
                           (slug, str(meta.get("name") or name), json.dumps(keys), str(meta.get("icon") or ""),
                            json.dumps(meta, ensure_ascii=False), now_iso()))
            self.L.commit()
        if not row:
            self.added["companies"] += 1

    def save_ladders(self, res, family: str) -> set:
        with_levels = set()
        for comp in (res.get("companies") if isinstance(res, dict) else None) or []:
            lv = [x for x in comp.get("levels") or [] if isinstance(x, dict) and x.get("level")]
            if not comp.get("companySlug") or not lv:
                continue
            with_levels.add(comp["companySlug"])
            for x in lv:
                if not self.dry:
                    self.L.execute("INSERT OR REPLACE INTO levels_ladders (company_slug, job_family_slug, level_name, level_order, updated_at) "
                                   "VALUES (?, ?, ?, ?, ?)", (comp["companySlug"], family, str(x["level"]), int(x.get("order") or 0), now_iso()))
                self.added["ladder_levels"] += 1
        if not self.dry:
            self.L.commit()
        return with_levels

    def save_pay(self, res, family: str, location: str) -> set:
        got = set()
        cur = str(res.get("currency") or "USD") if isinstance(res, dict) else "USD"
        for comp in (res.get("companies") if isinstance(res, dict) else None) or []:
            for x in comp.get("levels") or []:
                if not comp.get("companySlug") or not isinstance(x, dict) or not x.get("level"):
                    continue
                got.add(comp["companySlug"])
                if not self.dry:
                    self.L.execute(
                        "INSERT OR REPLACE INTO levels_salary_aggregates (company_slug, job_family_slug, location_slug, level_name, "
                        "secondary_level_name, median_tc, avg_tc, p10_tc, p90_tc, avg_base, avg_stock, avg_bonus, currency, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (comp["companySlug"], family, location, str(x["level"]), str(x.get("secondaryLevelName") or ""),
                         x.get("medianTotalCompensation"), x.get("averageTotalCompensation"), x.get("p10TotalCompensation"),
                         x.get("p90TotalCompensation"), x.get("averageBaseSalary"), x.get("averageStockPerYear"), x.get("averageBonus"),
                         cur, now_iso()))
                self.added["pay_rows"] += 1
        if not self.dry:
            self.L.commit()
        return got

    # ---- the run
    def match(self, key: str, name: str):
        q = query_name(name)
        res = self.c.tool("search-companies", {"searchText": q, "limit": 8})
        for item in res if isinstance(res, list) else []:
            if isinstance(item, dict) and item.get("slug") and norm(q) in (norm(item["slug"]), norm(item.get("name") or "")):
                return item
        first = res[0] if isinstance(res, list) and res and isinstance(res[0], dict) and res[0].get("slug") else None
        if first and len(norm(q)) >= 5 and (norm(q) in norm(first.get("name") or "") or norm(first.get("name") or "") in norm(q)):
            return first
        return None

    def run(self) -> dict:
        unmatched, nopay = self.targets()
        self.log(f"{len(unmatched)} sources with Singapore postings have no Levels.fyi company; "
                 f"{len(nopay)} Levels.fyi companies of ours have no pay data")
        new = {}                                                    # slug -> SG open postings
        for key, name, n in unmatched:
            if self.done("match:" + key):
                if self.st["found"].get(key):
                    new[self.st["found"][key]] = n
                continue
            item = self.match(key, name)
            if item:
                self.save_company(item["slug"], name, key, item)
                self.st["found"][key] = item["slug"]
                new[item["slug"]] = n
                self.log(f"  {key}: {item['slug']}")
            self.mark("match:" + key)
        if not self.st.get("slugs"):                               # fixed at the first run, so a resumed run asks the same batches
            self.st["slugs"] = [s for s, _n in sorted({**nopay, **new}.items(), key=lambda kv: -kv[1])]
        slugs = self.st["slugs"] + [s for s in new if s not in self.st["slugs"]]
        batches = [slugs[i:i + 5] for i in range(0, len(slugs), 5)]
        laddered = {f: set() for f in FAMILIES}
        for f in FAMILIES:
            for i, b in enumerate(batches):
                k = f"ladder:{f}:{','.join(b)}"
                if self.done(k):
                    laddered[f] |= set(self.st.get("laddered", {}).get(f, []))
                    continue
                got = self.save_ladders(self.c.tool("get-company-levels", {"companySlugs": b, "jobFamilySlug": f}), f)
                laddered[f] |= got
                self.st.setdefault("laddered", {}).setdefault(f, [])
                self.st["laddered"][f] = sorted(set(self.st["laddered"][f]) | got)
                self.mark(k)
        # companies listed without any ladder: one cheap probe first (software engineering, Singapore)
        bare = [s for s in slugs if not any(s in laddered[f] for f in FAMILIES)]
        answered = set(self.st.get("answered", []))
        for b in [bare[i:i + 5] for i in range(0, len(bare), 5)]:
            k = f"probe:{','.join(b)}"
            if not self.done(k):
                got = self.save_pay(self.c.tool("get-salaries-by-company-level",
                                                {"companySlugs": b, "jobFamilySlug": "software-engineer", "locationSlug": "singapore"}),
                                    "software-engineer", "singapore")
                answered |= got
                self.st["answered"] = sorted(answered)
                self.mark(k)
        probed = answered & set(bare)                               # their software-engineering pay in Singapore is already in
        for f in FAMILIES:
            for loc in LOCATIONS:
                ask = [s for s in slugs if (s in laddered[f] or s in answered)
                       and not (f == "software-engineer" and loc == "singapore" and s in probed)]
                for b in [ask[i:i + 5] for i in range(0, len(ask), 5)]:
                    k = f"pay:{f}:{loc}:{','.join(b)}"
                    if self.done(k):
                        continue
                    self.save_pay(self.c.tool("get-salaries-by-company-level", {"companySlugs": b, "jobFamilySlug": f, "locationSlug": loc}),
                                  f, loc)
                    self.mark(k)
        return {"requests": self.c.used, **self.added, "new_companies": len(new), "companies_asked": len(slugs)}


def report(run_id: str, status: str, phase: str, summary: dict, started: str) -> None:
    """Best effort: the run in Task Monitor (the full pull reported there too)."""
    payload = {"project": {"key": "job-tracker", "name": "Job Radar · 职位与薪资"},
               "task": {"id": "job-tracker:levels-fyi-topup", "name": "Levels.fyi 补拉（漏掉和没有薪资的公司）",
                        "description": "补拉 12 月 2 日全量拉取漏掉的公司，以及有公司页但没拉到薪资的公司（OCBC、UOB、Razer、HP 等）",
                        "schedule_kind": "daily", "schedule_expr": "每天 10:23 检查一次，额度恢复后补拉一次", "unit_name": "job-tracker-levels"},
               "run": {"id": run_id, "status": status, "started_at": started, "finished_at": now_iso() if status != "running" else None,
                       "phase": phase, "requests_total": summary.get("requests", 0), "items_fetched": summary.get("pay_rows", 0) +
                       summary.get("ladder_levels", 0), "breakdown": summary, "meta": {"target_db": "data/levels.db"}}}
    try:
        req = urllib.request.Request(REPORT_URL, data=json.dumps(payload, ensure_ascii=False).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:  # noqa: BLE001 - reporting must not stop the pull
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, default=400, help="at most this many requests in this run")
    ap.add_argument("--wait-until", default="", help="do nothing before this date (YYYY-MM-DD)")
    ap.add_argument("--dry-run", action="store_true", help="ask, but write nothing")
    ap.add_argument("--force", action="store_true", help="run even if data/levels-topup.done exists")
    a = ap.parse_args(argv)
    done_marker = config.DATA_DIR / "levels-topup.done"
    if config.role() != "primary":
        print(f"role {config.role()!r}: only the primary pulls")
        return 0
    if done_marker.exists() and not a.force:
        return 0
    if a.wait_until and date.today() < date.fromisoformat(a.wait_until):
        print(f"waiting until {a.wait_until}")
        return 0
    started, run_id = now_iso(), str(uuid.uuid4())
    client = Client(budget=a.budget)
    try:
        client.tool("search-companies", {"searchText": "OCBC", "limit": 1})        # is the quota back?
    except QuotaUsedUp as e:
        print(f"Levels.fyi quota still used up: {str(e)[:120]}")
        return 0
    levels_db = config.DATA_DIR / "levels.db"
    if not a.dry_run:                                                           # keep the database as it was
        backup = config.DATA_DIR.parent / "backups" / f"levels-before-topup-{datetime.now():%Y%m%d-%H%M%S}.db"
        backup.parent.mkdir(exist_ok=True)
        src, dst = sqlite3.connect(str(levels_db)), sqlite3.connect(str(backup))
        src.backup(dst)
        src.close()
        dst.close()
    report(run_id, "running", "补拉中", {}, started)
    with TopUp(client, levels_db, config.DB_PATH, config.DATA_DIR / "levels-topup.json", a.dry_run) as t:
        try:
            summary = t.run()
        except QuotaUsedUp as e:
            summary = {"requests": client.used, **t.added}
            print(f"stopped: {str(e)[:160]}; the next run resumes. {summary}")
            report(run_id, "failed", "额度用完，下次继续", summary, started)
            return 0
    print(f"done: {summary}")
    report(run_id, "completed", "完成", summary, started)
    if not a.dry_run:
        done_marker.write_text(json.dumps({"at": now_iso(), **summary}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
