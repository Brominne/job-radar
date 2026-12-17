"""Stratified selection of 3 profiles x 30 open SG postings = 90 pairs from a read-only jobs.db snapshot."""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
from pathlib import Path

from jobtracker.review import core
from .profiles import PROFILES

MAX_JD_CHARS = 7500
MAX_PER_COMPANY = 2
ADJACENT_FAMILIES = ("data-scientist", "hardware-engineer", "solution-architect", "product-manager")


def _parse_derived(rows) -> dict:
    out = {}
    for r in rows:
        try:
            out[r["field"]] = json.loads(r["value"])
        except (TypeError, ValueError):
            out[r["field"]] = r["value"]
    return out


def _truncate_jd(text: str) -> str:
    if len(text) <= MAX_JD_CHARS:
        return text
    return text[:MAX_JD_CHARS] + " …[truncated]"


def load_candidates(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT j.*, s.key AS source, s.name AS company
            FROM jobs j
            JOIN sources s ON s.id = j.source_id
            JOIN job_locations l ON l.job_id = j.id
            WHERE j.status = 'open'
              AND l.country = 'SG'
              AND j.review_engine LIKE 'local:jr-v3%'
            ORDER BY j.id
            """
        ).fetchall()

        df_rows = conn.execute(
            """
            SELECT job_id, field, value
            FROM derived_fields
            WHERE field IN ('job_family', 'track', 'std_level', 'employment_type', 'min_years', 'workplace_type', 'locations')
            """
        ).fetchall()
        by_job = {}
        for r in df_rows:
            by_job.setdefault(r["job_id"], []).append(r)

        cands = []
        for r in rows:
            df = _parse_derived(by_job.get(r["id"], []))
            fam = df.get("job_family")
            trk = df.get("track")
            lvl = df.get("std_level")
            if not fam or not trk or not isinstance(lvl, int):
                continue
            jd = core.jd_text(r)
            if len(jd) < 400:
                continue
            emp = df.get("employment_type") or r["employment_type"] or "unknown"
            min_y = df.get("min_years") if df.get("min_years") is not None else r["min_years"]
            wp = df.get("workplace_type") or r["workplace_type"] or "unknown"
            locs = df.get("locations") or [x for x in (r["locations_text"] or "").split("; ") if x]
            cands.append({
                "job_id": r["id"],
                "source": r["source"],
                "company": r["company"],
                "title": r["title"],
                "url": r["url"],
                "family": fam,
                "track": trk,
                "std_level": lvl,
                "min_years": min_y,
                "employment_type": emp,
                "workplace_type": wp,
                "locations": locs,
                "jd": _truncate_jd(jd),
            })
        return cands
    finally:
        conn.close()


def _take_diverse(pool: list[dict], count: int, comp_counts: dict, used_global: dict, rng: random.Random) -> list[dict]:
    """Pick up to `count` jobs respecting MAX_PER_COMPANY per profile and preferring jobs used less globally."""
    shuffled = pool[:]
    rng.shuffle(shuffled)
    shuffled.sort(key=lambda j: used_global.get(j["job_id"], 0))
    picked = []
    for j in shuffled:
        if len(picked) >= count:
            break
        if comp_counts.get(j["company"], 0) >= MAX_PER_COMPANY:
            continue
        picked.append(j)
        comp_counts[j["company"]] = comp_counts.get(j["company"], 0) + 1
        used_global[j["job_id"]] = used_global.get(j["job_id"], 0) + 1
    return picked


def build_dataset(cands: list[dict], seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    used_global: dict[int, int] = {}
    pairs = []

    for p_idx, prof in enumerate(PROFILES, start=1):
        p_lvl = prof["std_level"]
        pats = [re.compile(pat, re.I) for pat in prof["match_keywords"]]

        direct_pool, border_pool = [], []
        mis_lvl, mis_mgmt, mis_fam = [], [], []

        for j in cands:
            text = f"{j['title']}\n{j['jd']}"
            hits = sum(1 for pat in pats if pat.search(text))
            is_swe_ic = (
                j["family"] == "software-engineer"
                and j["track"] == "ic"
                and j["employment_type"] != "intern"
                and j["std_level"] != 0
            )
            if is_swe_ic and abs(j["std_level"] - p_lvl) <= 1:
                if hits >= 2:
                    direct_pool.append(j)
                else:
                    border_pool.append(j)
            elif j["family"] == "software-engineer" and j["track"] == "ic" and (
                j["employment_type"] == "intern" or j["std_level"] == 0 or abs(j["std_level"] - p_lvl) >= 2
            ):
                mis_lvl.append(j)
            elif j["family"] == "software-engineer" and j["track"] == "management":
                mis_mgmt.append(j)
            elif j["family"] in ADJACENT_FAMILIES:
                mis_fam.append(j)

        comp_counts: dict[str, int] = {}
        picked_direct = _take_diverse(direct_pool, 10, comp_counts, used_global, rng)
        picked_border = _take_diverse(border_pool, 12, comp_counts, used_global, rng)

        # Mismatch: target 3 level/intern + 2 management + 3 adjacent family = 8
        picked_mis = []
        picked_mis += _take_diverse(mis_lvl, 3, comp_counts, used_global, rng)
        picked_mis += _take_diverse(mis_mgmt, 2, comp_counts, used_global, rng)
        picked_mis += _take_diverse(mis_fam, 3, comp_counts, used_global, rng)
        if len(picked_mis) < 8:
            seen_ids = {x["job_id"] for x in picked_mis}
            rem = [x for x in (mis_lvl + mis_mgmt + mis_fam) if x["job_id"] not in seen_ids]
            picked_mis += _take_diverse(rem, 8 - len(picked_mis), comp_counts, used_global, rng)

        if len(picked_direct) != 10 or len(picked_border) != 12 or len(picked_mis) != 8:
            raise RuntimeError(
                f"Insufficient candidates for {prof['profile_id']}: "
                f"direct={len(picked_direct)}/10 (pool {len(direct_pool)}), "
                f"border={len(picked_border)}/12 (pool {len(border_pool)}), "
                f"mismatch={len(picked_mis)}/8 (pools {len(mis_lvl)}/{len(mis_mgmt)}/{len(mis_fam)})"
            )

        prof_rows = (
            [("direct", j) for j in picked_direct]
            + [("borderline", j) for j in picked_border]
            + [("mismatch", j) for j in picked_mis]
        )
        for idx, (bucket, j) in enumerate(prof_rows, start=1):
            pairs.append({
                "pair_id": f"p{p_idx}_{idx:03d}",
                "profile_id": prof["profile_id"],
                "bucket": bucket,
                **j,
            })

    return pairs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="Path to read-only jobs.db snapshot")
    ap.add_argument("--out", required=True, help="Output benchmark directory")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args(argv)

    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cands = load_candidates(Path(a.db))
    print(f"Loaded {len(cands)} reviewed open SG candidates (jd >= 400 chars)")

    pairs = build_dataset(cands, seed=a.seed)
    (out_dir / "profiles.json").write_text(json.dumps(PROFILES, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out_dir / "dataset.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for row in pairs:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    by_pb = {}
    for row in pairs:
        k = (row["profile_id"], row["bucket"])
        by_pb[k] = by_pb.get(k, 0) + 1
    print(f"Wrote {len(pairs)} pairs to {out_dir / 'dataset.jsonl'}: {by_pb}")


if __name__ == "__main__":
    main()
