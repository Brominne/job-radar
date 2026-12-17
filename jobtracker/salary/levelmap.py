"""Company level -> standard level (see taxonomy.STD_LEVELS).

Every company names its levels differently (Google L3-L10, ByteDance 1-2..4-2, Grab G3.., "Senior
Software Engineer"). Each ladder is placed on the standard scale by a small least-squares fit of

  * name anchors   - "Senior ..." is level 3, "Staff ..." 4, "Associate ..." 1, "Director" 6, ...
                     ("Senior" is the one title that means the same almost everywhere, so it weighs
                     most; "Principal" means very different things, so it weighs little);
  * code anchors   - a level code that the company's software ladder already placed (Google's L5 in
                     the sales ladder is the same L5), plus a few known ladders with opaque codes;
  * pay spacing    - between two rungs with pay data, the distance is the rise in median total
                     compensation divided by the usual rise per level (beta, about 0.3-0.4 in logs).
                     This is what puts Amazon's "Principal" near 4.5 instead of 6;
  * a weak prior   - neighbouring rungs are one level apart, the bottom rung of an unnamed ladder is
                     entry level (first-line manager for management ladders).

The result is monotone in the ladder order. Standard library only: it runs on the servers too, where the estimate
builds its ladders from data/levels.db (jobtracker.salary.levels_ref); the offline tools import it from here.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict

FAMILY_ORDER = ("software-engineer", "hardware-engineer", "data-scientist", "solution-architect",
                "technical-program-manager", "product-designer", "data-analyst", "product-manager", "sales",
                "software-engineering-manager")
MGMT_FAMILY = "software-engineering-manager"
LOC_PREF = ("united-states", "san-francisco-bay-area", "singapore")
BETA_DEFAULT = 0.36            # replaced by the estimate from named ladders (estimate_beta)

# Ladders whose codes say nothing and whose alignment is well known (Levels.fyi's own level charts).
KNOWN_CODES = {
    "google": {"L3": 1, "L4": 2, "L5": 3, "L6": 4, "L7": 5, "L8": 6, "L9": 7, "L10": 7.5},
    "amazon": {"L4": 1, "L5": 2, "L6": 3, "L7": 4.5, "L8": 6, "L10": 7},
    "bytedance": {"1-1": 0.8, "1-2": 1, "2-1": 2, "2-2": 3, "3-1": 4, "3-2": 5, "4-1": 6, "4-2": 7},
    "tencent": {"T4": 0.8, "T5": 1, "T6": 1.4, "T7": 1.8, "T8": 2.3, "T9": 3, "T10": 3.5, "T11": 4, "T12": 5,
                "T13": 5.7, "T14": 6.3, "T15": 7, "T16": 7.3, "T17": 7.5},
    "salesforce": {"L5": 1, "L6": 2, "L7": 3, "L8": 4, "L9": 5, "L10": 6, "L11": 7},
    "openai": {"L2": 1, "L3": 2, "L4": 3, "L5": 4, "L6": 5, "L7": 6},
    "stripe": {"L1": 1, "L2": 2, "L3": 3, "L4": 4, "L5": 5, "L6": 6, "L7": 7},
}

_CODE_TOKEN = re.compile(r"\b([A-Za-z]{1,5})\s?(\d{1,2}(?:\.\d)?)\b")
_PURE_CODE = re.compile(r"^(?:[A-Za-z]{1,7}\s)?(?:[A-Za-z]{1,7}[ -]?)?\d{1,2}(?:[.\-]\d{1,2})?$")
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5}
_NUM_LV = {1: (1.0, 1.0), 2: (2.0, 0.7), 3: (2.7, 0.4), 4: (3.3, 0.3), 5: (4.0, 0.3), 6: (4.5, 0.2)}
_IC_MANAGER = re.compile(r"\b(product|program|project|account|success|marketing|partner|relationship|category|"
                         r"community|portfolio|delivery|engagement|sales)\s+manag", re.I)


def is_code(name: str) -> bool:
    return bool(_PURE_CODE.match((name or "").strip()))


def codes_of(*names: str) -> list[str]:
    """Level codes mentioned in a rung's names: 'SDE II [L5]' -> ['L5'], 'Grade 10' -> ['GRADE10'], '2-1' -> ['2-1']."""
    out = []
    for n in names:
        n = (n or "").strip()
        if not n:
            continue
        if re.fullmatch(r"\d(?:[.\-]\d)", n):
            out.append(n)
            continue
        for a, b in _CODE_TOKEN.findall(n):
            if a.lower() in ("to", "of", "and", "level") or a.lower() in _ROMAN:
                continue
            out.append((a + b).upper())
    return out


def _trailing_number(t: str) -> int | None:
    m = re.search(r"\b(i{1,3}|iv|v|[1-6])\s*$", t)
    if not m:
        return None
    g = m.group(1)
    return _ROMAN.get(g) or int(g)


def name_anchor(name: str, family: str, is_bottom: bool, lower_half: bool = True,
                mts_base: bool = False) -> tuple[float, float, str] | None:
    """(standard level, weight, label) implied by a rung's name; None for a bare code.
    mts_base: the ladder starts at 'Member of Technical Staff' (Salesforce), so MTS is an ordinary engineer;
    elsewhere (AMD, Micron) MTS titles sit above Senior Engineer."""
    t = " ".join((name or "").lower().replace("sr.", "senior").replace("sr ", "senior ").split())
    if not t or is_code(t):
        return None
    if not mts_base and re.search(r"\bmts\b|member of technical staff", t):
        if re.search(r"\bpmts\b|principal", t):
            return 6.0, 0.4, "Principal MTS"
        if re.search(r"\bsmts\b|senior", t):
            return 5.0, 0.8, "Senior MTS"
        return 4.0, 0.8, "MTS"
    num = _trailing_number(t)
    bump = 0.5 if num == 2 else (0.8 if num and num >= 3 else 0.0)
    mgmt_word = re.search(r"\bmanager\b|\bsdm\b|\bdirector\b|\bvp\b|vice president|\bhead of\b|supervisor|team lead", t)
    if mgmt_word and not _IC_MANAGER.search(t):
        if re.search(r"\b(evp|executive vice president)\b", t):
            return 9.0, 1.0, "EVP"
        if re.search(r"\b(svp|senior vice president|senior vp)\b", t):
            return 8.5, 1.0, "SVP"
        if re.search(r"senior director", t):
            return 7.0, 1.5, "Senior Director"
        if re.search(r"\b(vp|vice president)\b", t):
            return 8.0, 1.0, "VP"
        if re.search(r"head of", t):
            return 6.5, 0.7, "Head"
        if re.search(r"director", t):
            return 6.0, 1.5, "Director"
        if re.search(r"senior (\w+ ){0,2}(manager|sdm)", t):
            return 5.0 + bump, 1.5, "Senior Manager"
        if re.search(r"supervisor|team lead|associate manager", t):
            return 3.5, 1.0, "Supervisor"
        return 4.0 + bump, 1.5, "Manager"
    if re.search(r"\b(director)\b", t):
        return 6.0, 1.0, "Director"
    if re.search(r"group (product manager|pm)\b", t):
        return 5.0, 0.8, "Group PM"
    if re.search(r"distinguished|\bfellow\b", t):
        return 7.0, 0.4, "Distinguished"
    if re.search(r"senior principal", t):
        return 6.5, 0.4, "Senior Principal"
    if re.search(r"principal", t):
        return 6.0 + (0.4 if num == 2 else 0.0), 0.4, "Principal"
    if re.search(r"senior staff", t):
        return 5.0, 1.0, "Senior Staff"
    if re.search(r"\bstaff\b", t):
        return 4.0 + bump, 1.5, "Staff"
    if re.search(r"senior expert", t):
        return 5.0, 0.5, "Senior Expert"
    if re.search(r"\bexpert\b", t):
        return 4.0, 0.5, "Expert"
    if re.search(r"\bchief\b", t):
        return 6.5, 0.3, "Chief"
    if re.search(r"architect|\bmaster\b", t):
        return 5.5, 0.2, "Architect"
    if re.search(r"\blead\b|technical leader", t):
        return 4.0 + bump, 0.6, "Lead"
    if re.search(r"\bsenior\b", t):
        return 3.0 + bump, 3.0, "Senior"
    if re.search(r"\b(associate|junior|jr|entry|graduate|apprentice|specialist)\b", t) and "senior" not in t:
        return 1.0, 1.5, "Entry"
    if num:
        lv, w = _NUM_LV[num]
        return lv, w, f"#{num}"
    if lower_half and re.fullmatch(r"[a-z /&()\-]+", t):
        return (1.5 if is_bottom else 2.0), 0.5, "plain title"
    return None


def _sub(name: str):
    m = re.fullmatch(r"\D*(\d{1,2})[.\-](\d)", (name or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def prior_steps(names: list[str], has_info: bool) -> list[float]:
    """Expected distance between neighbouring rungs when pay says nothing: 1 level, half a level between
    sub-levels of the same grade (P6.1 -> P6.2), and a compressed step on long ladders nothing is known about."""
    n = len(names)
    base = 1.0 if (has_info or n <= 7) else 6.0 / (n - 1)
    out = []
    for a, b in zip(names, names[1:]):
        sa, sb = _sub(a), _sub(b)
        out.append(0.5 if (sa and sb and sa[0] == sb[0]) else base)
    return out


def _lstsq(n: int, rows, rhs) -> list:
    """Least squares for sparse rows [(column, value), ...]: normal equations, Gaussian elimination with partial
    pivoting. The systems here are tiny (one unknown per rung) and full rank (an anchor plus a chain of differences)."""
    a = [[0.0] * n for _ in range(n)]
    b = [0.0] * n
    for row, y in zip(rows, rhs):
        for i, u in row:
            b[i] += u * y
            for j, v in row:
                a[i][j] += u * v
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(a[r][c]))
        a[c], a[p], b[c], b[p] = a[p], a[c], b[p], b[c]
        for r in range(c + 1, n):
            f = a[r][c] / a[c][c]
            if f:
                for k in range(c, n):
                    a[r][k] -= f * a[c][k]
                b[r] -= f * b[c]
    x = [0.0] * n
    for c in range(n - 1, -1, -1):
        x[c] = (b[c] - sum(a[c][k] * x[k] for k in range(c + 1, n))) / a[c][c]
    return x


def _solve(n: int, anchors, incs, prior_step, default_bottom: float, cap: float) -> list:
    rows, rhs = [], []
    if not anchors:
        anchors = [(0, default_bottom, 1.0)]
    for i, a, w in anchors:
        rows.append([(i, math.sqrt(w))]); rhs.append(math.sqrt(w) * a)
    for i, j, d, w in incs:
        rows.append([(j, math.sqrt(w)), (i, -math.sqrt(w))]); rhs.append(math.sqrt(w) * d)
    covered = set()
    for i, j, _d, _w in incs:
        covered.update(range(i, j))
    for i in range(n - 1):
        w0 = 0.05 if i in covered else 0.4            # where pay says nothing, rungs are one level apart
        rows.append([(i + 1, math.sqrt(w0)), (i, -math.sqrt(w0))]); rhs.append(math.sqrt(w0) * prior_step[i])
    s = _lstsq(n, rows, rhs)
    s[0] = min(max(s[0], 0.8), cap)
    for i in range(1, n):
        s[i] = max(s[i], s[i - 1] + 0.2)
    for i in range(n - 1, -1, -1):                      # keep the top inside the scale without breaking the order
        s[i] = min(s[i], cap - 0.1 * (n - 1 - i))
    return s


def _tc_series(rungs, cells):
    """Pick one location and return [(rung index, median total comp)] for the rungs that have pay there."""
    best = None
    for loc in LOC_PREF:
        pts = [(i, cells[(name, loc)]) for i, name in enumerate(rungs) if cells.get((name, loc))]
        if best is None or len(pts) > len(best[1]) + (1 if loc != "united-states" else 0):
            best = (loc, pts)
    return best if best and len(best[1]) >= 2 else (None, [])


def _increments(pts, beta):
    out = []
    for (i, a), (j, b) in zip(pts, pts[1:]):
        gap = j - i
        d = math.log(b / a) / beta if a > 0 and b > 0 else gap
        d = min(max(d, 0.35 * gap), 1.6 * gap)
        out.append((i, j, d, 2.0 / gap))
    return out


def load(levels_conn):
    ladders = defaultdict(list)       # (slug, family) -> [(order, name)]
    for slug, fam, name, order in levels_conn.execute(
            "select company_slug,job_family_slug,level_name,level_order from levels_ladders"):
        ladders[(slug, fam)].append((order, name))
    second = {}
    tc = defaultdict(dict)            # (slug, family) -> {(name, loc): median tc}
    seen = defaultdict(set)
    for slug, fam, loc, name, sec, med, avg in levels_conn.execute(
            "select company_slug,job_family_slug,location_slug,level_name,secondary_level_name,median_tc,avg_tc "
            "from levels_salary_aggregates"):
        if sec:
            second[(slug, fam, name)] = sec
        v = med or avg
        if v and v > 0:
            tc[(slug, fam)][(name, loc)] = v
        seen[(slug, fam)].add(name)
    for key, names in seen.items():       # a level with pay but missing from the ladder goes on top
        have = {n for _o, n in ladders[key]}
        top = max([o for o, _n in ladders[key]], default=-1)
        extra = sorted(names - have)
        if not have:                      # no ladder at all: the pay gives the order (names alone do not)
            cells = tc[key]
            loc = max(LOC_PREF, key=lambda lc: (sum(1 for n in extra if cells.get((n, lc))), -LOC_PREF.index(lc)))
            extra.sort(key=lambda n: (cells.get((n, loc)) is None, cells.get((n, loc)) or 0, n))
        for n in extra:
            top += 1
            ladders[key].append((top, n))
    for key in ladders:
        ladders[key].sort()
    return ladders, second, tc


def estimate_beta(ladders, second, tc) -> tuple[float, list]:
    """Usual rise in log(median TC) per standard level, from ladders that name both ends of a span."""
    obs = []
    for (slug, fam), rungs in ladders.items():
        if fam == MGMT_FAMILY:
            continue
        names = [n for _o, n in rungs]
        loc, pts = _tc_series(names, tc[(slug, fam)])
        if not pts:
            continue
        val = dict(pts)
        strong = {}
        for i, n in enumerate(names):
            for cand in (n, second.get((slug, fam, n), "")):
                a = name_anchor(cand, fam, i == 0)
                if a and a[2] in ("Senior", "Staff", "Senior Staff", "Entry") and i in val:
                    strong.setdefault(a[2], (i, a[0]))
        for lo, hi in (("Entry", "Senior"), ("Senior", "Staff"), ("Staff", "Senior Staff"), ("Senior", "Senior Staff")):
            if lo in strong and hi in strong:
                (i, a), (j, b) = strong[lo], strong[hi]
                if j > i and val[j] > val[i]:
                    obs.append((slug, fam, lo, hi, math.log(val[j] / val[i]) / (b - a)))
    vals = sorted(o[-1] for o in obs)
    beta = vals[len(vals) // 2] if len(vals) >= 8 else BETA_DEFAULT
    return beta, obs


def build(levels_conn):
    """Returns (rows, info). rows: dicts with company_slug, family, level_name, level_order, secondary_name,
    std_level, track, method, anchor, beta."""
    ladders, second, tc = load(levels_conn)
    beta_g, beta_obs = estimate_beta(ladders, second, tc)
    by_company = defaultdict(list)
    for slug, fam in ladders:
        by_company[slug].append(fam)
    rows, betas = [], {}
    for slug, fams in sorted(by_company.items()):
        fams.sort(key=lambda f: FAMILY_ORDER.index(f) if f in FAMILY_ORDER else 99)
        code_map = dict(KNOWN_CODES.get(slug, {}))
        code_map = {k.upper(): float(v) for k, v in code_map.items()}
        known = set(code_map)
        beta_c = beta_g
        for fam in fams:
            names = [n for _o, n in ladders[(slug, fam)]]
            n = len(names)
            mgmt = fam == MGMT_FAMILY
            anchors, why = [], {}
            mts_base = bool(re.search(r"\bmts\b|member of technical staff", names[0].lower()))
            for i, name in enumerate(names):
                sec = second.get((slug, fam, name), "")
                hit = next((c for c in codes_of(name, sec) if c in code_map), None)
                if hit:
                    anchors.append((i, code_map[hit], 5.0 if hit in known else 4.0))
                    why[i] = ("known" if hit in known else "code", hit)
                    continue
                low = i < max(2, n / 2)
                cands = [a for a in (name_anchor(name, fam, i == 0, low, mts_base),
                                     name_anchor(sec, fam, i == 0, low, mts_base)) if a]
                if cands:
                    a = max(cands, key=lambda x: x[1])
                    anchors.append((i, a[0], a[1]))
                    why[i] = ("name", a[2])
            loc, pts = _tc_series(names, tc[(slug, fam)])
            anchors_real = bool(anchors)
            cap = 9.0 if mgmt else 7.5
            bottom = 4.0 if mgmt else 1.0
            if anchors and not any(i == 0 for i, _a, _w in anchors) and not mgmt:
                anchors.append((0, 1.0, 0.15))              # weak: ladders usually start at entry level
            steps = prior_steps(names, bool(anchors or pts))
            s = _solve(n, anchors, _increments(pts, beta_c), steps, bottom, cap)
            strong = [i for i, (kind, lab) in why.items() if kind in ("known", "code") or lab in ("Senior", "Staff", "Senior Staff", "Entry", "Manager", "Director", "Senior Manager")]
            if fam == fams[0] and len(pts) >= 3 and len(strong) >= 2:
                xs = [s[i] for i, _v in pts]
                ys = [math.log(v) for _i, v in pts]
                if max(xs) - min(xs) >= 1.5:
                    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)       # slope of the least-squares line
                    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
                    k = len(pts)
                    beta_c = min(max((k * b + 4 * beta_g) / (k + 4), 0.22, ), 0.6)
                    s = _solve(n, anchors, _increments(pts, beta_c), steps, bottom, cap)
            betas[slug] = beta_c
            for i, name in enumerate(names):
                sec = second.get((slug, fam, name), "")
                kind, lab = why.get(i, ("spacing" if i in {p[0] for p in pts} else "prior", ""))
                std = round(float(s[i]), 1)
                if kind != "prior" and (anchors_real or pts):     # a ladder nothing is known about teaches no codes
                    for c in codes_of(name, sec):
                        code_map.setdefault(c, std)
                t = (name + " " + sec).lower()
                track = "mgmt" if (mgmt or (re.search(r"\bmanager\b|director|\bvp\b|vice president|head of", t)
                                            and not _IC_MANAGER.search(t))) else "ic"
                rows.append({"company_slug": slug, "family": fam, "level_name": name, "level_order": i,
                             "secondary_name": sec, "std_level": std, "track": track, "method": kind, "anchor": lab,
                             "pay_loc": loc or "", "beta": round(beta_c, 3)})
    info = {"beta_global": beta_g, "beta_obs": beta_obs, "beta_company": betas}
    return rows, info


if __name__ == "__main__":
    import sqlite3
    import sys
    conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro&immutable=1", uri=True)
    rows, info = build(conn)
    fam = sys.argv[2] if len(sys.argv) > 2 else "software-engineer"
    print(f"beta_global={info['beta_global']:.3f} from {len(info['beta_obs'])} spans")
    cur = None
    for r in rows:
        if r["family"] != fam:
            continue
        if r["company_slug"] != cur:
            cur = r["company_slug"]
            print(f"\n{cur} (beta {r['beta']}):", end=" ")
        sec = f"[{r['secondary_name']}]" if r["secondary_name"] else ""
        print(f"{r['level_name']}{sec}={r['std_level']}({r['method'][0]}{':' + r['anchor'] if r['anchor'] else ''})", end=" | ")
    print()
