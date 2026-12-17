"use strict";
/* Job Radar dashboard. Vanilla JS, no build step, no dependencies.
   All postings are loaded once; search, filtering, facet counts and sorting run in the browser. */
(function () {

// ═════════════ constants ═════════════
const LEVELS = { 0: "实习", 1: "初级", 2: "中级", 3: "高级", 4: "总监+", none: "未知" };
const LEVEL_KEYS = ["0", "1", "2", "3", "4", "none"];
const DEGREES = { 0: "不要求", 1: "副学士", 2: "本科", 3: "硕士", 4: "博士", none: "未注明" };
const DEGREE_KEYS = ["0", "1", "2", "3", "4", "none"];
const EMPLOYMENT = { full_time: "全职", intern: "实习", contract: "合同", temporary: "临时", part_time: "兼职", none: "未注明" };
const WORKPLACE = { onsite: "现场办公", hybrid: "混合", remote: "远程", none: "未注明" };
const REVIEW = { verified: "已审核", invalid: "未通过", none: "未审核" };
// names the AI review uses → the numeric scales of the parsed fields
const AI_LEVEL = { intern: 0, early: 1, mid: 2, advanced: 3, director: 4 };
const AI_DEGREE = { none: 0, associate: 1, bachelor: 2, master: 3, phd: 4 };
const AI_FIELD = { title: "标题", org: "部门", locations: "地点", workplace_type: "办公方式", employment_type: "雇佣类型", level: "级别", min_years: "经验年限",
  degree: "最低学历", requisition_id: "招聘编号", posted_date: "发布日期", tags: "标签", salary: "薪资", summary: "摘要",
  job_family: "岗位大类", track: "路线", std_level: "标准职级" };
// AI review v3: job family and standard level (jobtracker/salary/taxonomy.py AI_FAMILIES, STD_LEVELS)
const FAMILY = { "software-engineer": "软件工程", "hardware-engineer": "硬件/制造工程", "data-scientist": "数据科学/研究", "data-analyst": "数据分析", "product-manager": "产品经理",
  "product-designer": "设计", "technical-program-manager": "技术项目经理", "solution-architect": "解决方案/售前", sales: "销售", "customer-success": "客户成功", support: "客服/支持",
  marketing: "市场", operations: "运营/战略", finance: "财务", legal: "法务", "compliance-risk": "合规/风控", "policy-trust-safety": "政策/信任与安全", people: "人力/招聘",
  "trading-investment": "交易/投资", it: "IT/信息安全运营", admin: "行政", other: "其他" };
const FAMILY_F = Object.assign({}, FAMILY, { none: "未分类" });        // filter values: "none" = the AI review has not classified it yet
const TECH_FAMILIES = ["software-engineer", "hardware-engineer", "data-scientist", "product-manager", "product-designer", "technical-program-manager"];   // = taxonomy.ESTIMATE_FAMILIES
const STD_LEVEL = ["实习", "入门", "中级", "高级", "Staff / 一线经理", "Senior Staff / 高级经理", "Principal / 总监", "Distinguished / 高级总监", "副总裁", "高级副总裁及以上"];
const AI_STATUS = { ok: "与解析一致", corrected: "修正", filled: "补充", unknown: "原文未提及", stated: "原文写明", estimated: "估算" };
const STAGES = [["starred", "收藏"], ["applying", "准备投"], ["applied", "已投递"], ["interview", "面试中"], ["offer", "Offer"], ["closed", "已结束"], ["hidden", "不感兴趣"]];
const STAGE_NAME = Object.assign({ none: "未标记" }, Object.fromEntries(STAGES));
const STAGE_KEYS = ["none"].concat(STAGES.map((s) => s[0]));
const MARKED = ["starred", "applying", "applied", "interview", "offer", "closed"];
const YEARS = [["0-1", "≤1 年"], ["2-3", "2–3 年"], ["4-5", "4–5 年"], ["6-8", "6–8 年"], ["9+", "9 年以上"], ["na", "未注明"]];
const SALARY = [["stated", "原文写明"], ["est", "模型估算"], ["none", "没有"]];
const SALARY_B = [["m5", "<5k"], ["m8", "5–8k"], ["m12", "8–12k"], ["m20", "12–20k"], ["m20p", "≥20k"]];      // monthly upper bound, original currency
const PERIOD = { month: "月", year: "年", hour: "时" };
const POSTED = [["1", "24 小时"], ["3", "3 天"], ["7", "7 天"], ["30", "30 天"]];
const FOUND = [["1", "24 小时"], ["7", "7 天"]];
const STATUS = [["open", "在招"], ["closed", "已下架"], ["all", "全部"]];
const SORTS = [["posted", "最新发布"], ["relevance", "相关度"], ["found", "最新发现"], ["updated", "最近更新"], ["salary", "薪资上限"], ["years", "经验要求 少→多"], ["title", "标题 A→Z"], ["fit", "简历适配度"]];
// resume matching (resume.js, jobtracker/resumes.py): with ?resume=<id> every row carries its fit for that resume
const FIT = { strong: "强匹配", good: "值得投", weak: "偏弱", no: "不匹配", excluded: "规则排除", none: "未匹配" };
const GROUPS = [["fit", "简历适配度", 1], ["time", "发布时间", 1], ["source", "公司", 1], ["org", "部门 / 子品牌", 0], ["family", "岗位大类", 1], ["level", "级别", 1], ["years", "经验要求", 1], ["employment", "雇佣类型", 0],
  ["tag", "技能 / 方向", 1], ["loc", "地点 · 办公方式", 0], ["salary", "薪资", 0], ["degree", "最低学历", 0], ["review", "AI 审核", 0], ["stage", "我的标记", 1], ["status", "职位状态", 0]];
const CUR = { USD: "$", SGD: "S$", GBP: "£", EUR: "€", INR: "₹", JPY: "¥", CNY: "¥", AUD: "A$", HKD: "HK$" };
const CO_COLOR = { google: "#4c8df6", amazon: "#f5a623", salesforce: "#1aa3e8", nvidia: "#76b900", tencent: "#2456e6", tiktok: "#ff3b6b", sea: "#f2622e",
  garena: "#c81e1e", grab: "#00b14f", stripe: "#635bff", databricks: "#e8452c", openai: "#8b93a1", airwallex: "#a855f7" };
const APPROX_POSTED = new Set(["tiktok"]);      // posted_at is derived from the posting id
const DAY = 864e5, CHUNK = 150, PAGE_SIZES = [20, 50, 100, 200];
const ARR = ["source", "org", "country", "workplace", "level", "years", "employment", "family", "tag", "salary", "degree", "review", "stage", "fit"];
const DEF = { q: "", status: "open", posted_days: "", found_days: "", tag_mode: "any", sort: "", group: "", page: "", resume: "" };

const svg = (d, w = 16, sw = 1.9) => `<svg width="${w}" height="${w}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
const I = {
  star: svg('<path d="m12 3.6 2.6 5.3 5.8.8-4.2 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.2-4.1 5.8-.8z"/>', 16, 1.7),
  eyeOff: svg('<path d="M4 4l16 16M10.6 6.2A9.6 9.6 0 0 1 12 6c5.5 0 9 6 9 6a15.6 15.6 0 0 1-3.1 3.6M6.5 7.6A15.3 15.3 0 0 0 3 12s3.5 6 9 6c1.2 0 2.3-.3 3.3-.7M9.9 10a3 3 0 0 0 4.1 4.1"/>', 15, 1.8),
  undo: svg('<path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>', 15),
  chev: svg('<path d="m9 6 6 6-6 6"/>', 12, 2.4),
  x: svg('<path d="M6 6l12 12M18 6 6 18"/>', 14, 2.2),
  xs: svg('<path d="M7 7l10 10M17 7 7 17"/>', 11, 2.6),
  ext: svg('<path d="M14 5h5v5M19 5l-8 8M11 6H7a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-4"/>', 14),
  link: svg('<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>', 15),
  note: svg('<path d="M5 19h4l10-10-4-4L5 15v4zM13.5 6.5l4 4"/>', 11, 2.2),
  up: svg('<path d="m6 15 6-6 6 6"/>', 16, 2.1), down: svg('<path d="m6 9 6 6 6-6"/>', 16, 2.1),
  sun: svg('<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4"/>', 17, 1.8),
  moon: svg('<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z"/>', 17, 1.8),
  auto: svg('<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5v17a8.5 8.5 0 0 0 0-17z" fill="currentColor"/>', 17, 1.8),
  empty: svg('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6M8.5 11h5"/>', 40, 1.5),
  refresh: svg('<path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/>', 15, 2),
  lock: svg('<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>', 13, 2.1),
};
// marks a value that the AI review supplied because the parsed posting had none
const AIM = '<svg class="aim" width="9" height="9" viewBox="0 0 24 24" aria-label="AI 审核补充"><path fill="currentColor" d="M12 1.5 14.6 9.4 22.5 12 14.6 14.6 12 22.5 9.4 14.6 1.5 12 9.4 9.4Z"/></svg>';

// ═════════════ helpers ═════════════
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nf = (n) => Number(n || 0).toLocaleString("en-US");
const isMobile = () => matchMedia("(max-width: 760px)").matches;
let regionNames = null;
try { regionNames = new Intl.DisplayNames(["zh-CN"], { type: "region" }); } catch (e) { /* older browsers */ }
const countryName = (c) => { try { return (regionNames && regionNames.of(c)) || c; } catch (e) { return c; } };
const coColor = (key) => {
  if (CO_COLOR[key]) return CO_COLOR[key];
  let h = 0; for (const ch of String(key)) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return `hsl(${h} 62% 52%)`;
};
function ago(ms, now) {
  if (ms == null) return "";
  const s = Math.max(0, ((now || B.now()) - ms) / 1000);
  if (s < 3600) return `${Math.max(1, Math.floor(s / 60))} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  const d = Math.floor(s / 86400);
  if (d < 30) return `${d} 天前`;
  if (d < 365) return `${Math.floor(d / 30)} 个月前`;
  return `${Math.floor(d / 365)} 年前`;
}
const fmtDT = (iso) => (iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—");
// The pay to show for a posting: what the posting states (parsed, or read by the AI review with a verified quote),
// otherwise the salary model's estimate (j.est, technical roles only; jobtracker/salary). An estimate is never shown
// without saying so. Pay the posting states for another of its locations (j.pay_elsewhere = that country, set by the
// server: a US range on a "Singapore; New York" opening) is not Singapore's pay: the estimate comes first then (the
// stated pay rides along as .also), and without an estimate it is shown with its country (.where).
// Mirrors alerts.eff_salary.
function effSalary(j) {
  const stated = j.salary_max ? { min: j.salary_min, max: j.salary_max, cur: j.salary_currency, per: j.salary_period || null, basis: "stated", ai: false, where: j.pay_elsewhere || null } : null;
  if (stated && !stated.where) return stated;
  const s = j.ai && j.ai.salary;
  if (!stated && s && s.max && s.basis === "stated") return { min: s.min, max: s.max, cur: s.currency, per: s.period || null, basis: "stated", ai: true, conf: null };
  const e = j.est;
  if (e && e.max) return { min: e.min, max: e.max, cur: e.cur, per: e.per || null, basis: "est", ai: false, conf: null, tier: e.tier || null, why: e.why || "", also: stated };
  return stated;
}
const monthly = (s) => (s.per === "year" || (!s.per && s.max >= 30000) ? s.max / 12 : s.per === "hour" ? s.max * 173 : s.max);
const salaryBucket = (m) => (m < 5000 ? "m5" : m < 8000 ? "m8" : m < 12000 ? "m12" : m < 20000 ? "m20" : "m20p");
function salaryText(s) {                         // "S$10–15k/月", "$138–200k/年", "S$800–1.5k/月"
  if (!s) return "";
  const sym = CUR[s.cur] || (s.cur ? s.cur + " " : "");
  const k = (n) => (n >= 10000 ? String(Math.round(n / 1000)) : String(Math.round(n / 100) / 10));
  const both = s.min && s.min !== s.max;
  const num = s.max >= 1000 ? (both ? (s.min >= 1000 ? k(s.min) : String(s.min)) + "–" : "") + k(s.max) + "k" : (both ? s.min + "–" : "") + s.max;
  return sym + num + (PERIOD[s.per] ? "/" + PERIOD[s.per] : "");
}
const salaryTitle = (s) => (s.basis === "est"
  ? (s.also ? `模型估算：职位描述里写的是${countryName(s.also.where)}的薪资（${salaryText(s.also)}），没有写新加坡的。` : "模型估算：职位描述里没有写薪资。") + (s.why || "按同公司同职级的薪资数据推算，仅供参考")
  : s.where ? `职位描述里写明的是${countryName(s.where)}的薪资，不是新加坡的`
    : s.ai ? "职位描述里写明的薪资（由 AI 审核从原文读出，引文已核对）" : "职位描述里写明的薪资");
// The small tag in front of a pay figure that is not the posting's own Singapore pay: "估" or the country it is for
const payTag = (s, est) => (s.basis === "est" ? `<i class="estb">${est}</i>` : s.where ? `<i class="estb">${esc(countryName(s.where))}</i>` : "");
function hl(text, ranges) {
  text = String(text ?? "");
  if (!ranges || !ranges.length) return esc(text);
  ranges.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  let out = "", p = 0;
  for (const [s, e, fz] of ranges) {
    if (s < p || e <= s) continue;
    out += esc(text.slice(p, s)) + (fz ? '<mark class="fz">' : "<mark>") + esc(text.slice(s, e)) + "</mark>";
    p = e;
  }
  return out + esc(text.slice(p));
}
// Posting descriptions are third-party HTML: render through a strict allow-list.
const ALLOWED = new Set(["P", "UL", "OL", "LI", "BR", "B", "STRONG", "I", "EM", "H3", "H4", "A", "SPAN", "DIV", "U"]);
function sanitize(html) {
  const doc = new DOMParser().parseFromString(html || "", "text/html");
  const clean = (node) => {
    for (const el of [...node.children]) {
      clean(el);
      if (!ALLOWED.has(el.tagName)) {
        if (["SCRIPT", "STYLE", "IFRAME", "OBJECT", "EMBED", "FORM", "IMG", "SVG", "MATH", "LINK", "META", "TEMPLATE", "NOSCRIPT"].includes(el.tagName)) el.remove();
        else el.replaceWith(...el.childNodes);
        continue;
      }
      for (const a of [...el.attributes]) {
        if (el.tagName === "A" && a.name === "href" && /^https?:/i.test(a.value)) continue;
        el.removeAttribute(a.name);
      }
      if (el.tagName === "A") { el.target = "_blank"; el.rel = "noopener noreferrer"; }
    }
  };
  clean(doc.body);
  return doc.body.innerHTML;
}
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "#");

// ═════════════ preferences (per browser) ═════════════
const P = { theme: "auto", side: true, sum: false, open: {}, ps: 50 };
try { Object.assign(P, JSON.parse(localStorage.getItem("jt.prefs") || "{}")); } catch (e) { /* storage unavailable */ }
const savePrefs = () => { try { localStorage.setItem("jt.prefs", JSON.stringify(P)); } catch (e) { /* ignore */ } };

// ═════════════ backend ═════════════
async function apiGet(path, params) {
  const url = "api/" + path + (params ? "?" + params : "");
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status} ${url}`);
  return r.json();
}
const RealBackend = {
  now: () => Date.now(),
  // One page of the list plus the counts the page shows about the whole result (jobtracker/listing.py).
  list: (params) => apiGet("list", params),
  stats: () => apiGet("stats"),
  detail: (id) => apiGet("jobs/" + id),
  runs: () => apiGet("runs"),
  excluded: () => apiGet("excluded"),
  alerts: () => apiGet("alerts"),
  alertPreview: (id) => apiGet(`alerts/${id}/preview`),
  async alertPost(path, body) {
    const r = await fetch("api/" + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    let data = null; try { data = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) { const err = new Error((data && data.error) || String(r.status)); err.readonly = r.status === 403 && !!data && data.role === "standby"; throw err; }
    return data;
  },
  reviewProgress: () => apiGet("review-progress"),
  async setState(id, patch) {
    const r = await fetch(`api/jobs/${id}/state`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch) });
    if (!r.ok) {
      let body = null; try { body = await r.json(); } catch (e) { /* not JSON */ }
      const err = new Error(String(r.status));
      err.readonly = r.status === 403 && !!body && body.role === "standby";      // the read-only standby refuses every write
      throw err;
    }
    return r.json();
  },
};
const B = window.JT_BACKEND || RealBackend;

// ═════════════ state ═════════════
const DEF_COUNTRY = ["SG"];     // the list shows Singapore unless the URL says otherwise ("country=*" = every country)
function freshFilters() { const f = { ...DEF }; for (const k of ARR) f[k] = []; f.country = [...DEF_COUNTRY]; return f; }
const S = {
  tab: "jobs", f: freshFilters(), ready: false, statsReady: false, items: [], byId: new Map(), stats: null, sources: [], srcByKey: new Map(),
  total: 0, page: 1, pages: 1, sortKey: "", srv: null, groups: null, buckets: null, version: 0, metaVersion: -1,
  sr: null, view: [], nav: [], shown: 0, counts: null, tiles: null, cur: null, drawer: null, pushed: false,
  readonly: false, review: null,
  ui: { orgQ: "", orgAll: false, tagAll: false, gclosed: new Set() },
  all: { tags: [], orgCo: new Map(), sources: [], count: 0 },
};

// ═════════════ data preparation ═════════════
const shortCo = (name) => String(name || "").split(/[（(/]/)[0].trim();
const yearsBucket = (y) => (y == null ? "na" : y <= 1 ? "0-1" : y <= 3 ? "2-3" : y <= 5 ? "4-5" : y <= 8 ? "6-8" : "9+");
const ts = (iso) => { if (!iso) return null; const t = Date.parse(iso); return Number.isNaN(t) ? null : t; };
function prepState(j) { j._st = j.stage || "none"; }
/* Display rule for the AI review layer (j.ai, verified postings only): what the source says always wins; a field the
   parsed posting leaves empty is filled from the review and remembered in j._ai so the UI can mark it. */
function prep(j) {
  j.tags = j.tags || []; j.countries = j.countries || [];
  const ai = j.ai || null, F = (j._ai = {});
  const aiv = (k) => { const v = ai ? ai[k] : null; return v == null || v === "unknown" || v === "" ? null : v; };
  const fill = (key, base, alt) => { if (base != null && base !== "") return base; if (alt != null) F[key] = 1; return alt; };
  j._co = shortCo(j.company || j.source);
  j._org = fill("org", (j.org || "").trim() || null, typeof aiv("org") === "string" ? aiv("org").trim() : null) || "";
  j._orgShow = j._org && j._org.toLowerCase() !== j._co.toLowerCase() ? j._org : "";
  const aiLocs = Array.isArray(aiv("locations")) ? aiv("locations").join("; ") : null;
  const parts = (fill("loc", j.locations_text || null, aiLocs) || "").split(/;\s*/).map((s) => s.trim()).filter(Boolean);
  const clean = (p) => p.replace(/^[A-Z]{2}\s+-\s+/, "");
  let i = parts.findIndex((p) => /singapore/i.test(p)); if (i < 0) i = 0;
  j._locs = parts.map(clean);
  j._loc = parts.length ? clean(parts[i]) : "";
  j._locN = Math.max(0, parts.length - 1);
  j._locPlain = parts.length <= 1 && /^singapore$/i.test(j._loc);
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  j._level = fill("level", j.level, AI_LEVEL[aiv("level")] ?? null);
  j._years = fill("years", j.min_years, num(aiv("min_years")));
  j._degree = fill("degree", j.degree, AI_DEGREE[aiv("degree")] ?? null);
  const known = (map, v) => (typeof v === "string" && v !== "none" && map[v] ? v : null);
  j._emp = fill("emp", known(EMPLOYMENT, j.employment_type), known(EMPLOYMENT, aiv("employment_type")));
  j._wp = fill("wp", known(WORKPLACE, j.workplace_type) || (j.remote ? "remote" : null), known(WORKPLACE, aiv("workplace_type")));
  j._lv = j._level == null ? "none" : String(j._level);
  j._yr = yearsBucket(j._years);
  j._dg = j._degree == null ? "none" : String(j._degree);
  j._salary = effSalary(j);
  j._salM = j._salary ? monthly(j._salary) : 0;
  j._sal = j._salary ? [j._salary.basis, salaryBucket(j._salM)] : ["none"];
  j._salText = salaryText(j._salary);
  j._rv = j.review_status === "verified" ? "verified" : j.review_status === "invalid" ? "invalid" : "none";
  j._fam = FAMILY[aiv("job_family")] ? aiv("job_family") : "none";
  j._tagset = new Set(j.tags);
  j._aitags = Array.isArray(aiv("tags")) ? aiv("tags").filter((t) => typeof t === "string" && !j._tagset.has(t)) : [];   // searchable, shown in the details
  j._aisum = typeof aiv("summary") === "string" ? aiv("summary") : "";
  j._pt = ts(j.posted_at); j._ft = ts(j.first_seen); j._ut = ts(j.updated_at); j._ct = ts(j.closed_at);
  prepState(j);
}
function ingestStats(st) {
  S.stats = st;
  S.sources = (st.sources || []).slice();
  S.srcByKey = new Map(S.sources.map((s) => [s.key, s]));
  S.statsReady = true;
}
// A list row from the server, with the page's display values.
function prepRow(j) {
  prep(j);
  // "newly found" = first seen after that source's first full pass (same rule as the server's found_days filter)
  const base = ts(S.srcByKey.get(j.source) && S.srcByKey.get(j.source).baseline_at);
  j._fresh = base != null && j._ft != null && j._ft > base;
  return j;
}
const toMaps = (c) => { const o = {}; for (const k in c) o[k] = k === "status" ? c[k] : new Map(Object.entries(c[k])); return o; };
function setMeta(r) {
  S.all.tags = r.meta.tags || [];
  S.all.orgCo = new Map(Object.entries(r.meta.org_co || {}).map(([o, cos]) => [o, new Set(cos)]));
  S.all.sources = r.meta.sources || [];
  S.metaVersion = r.version;
}
function ingestPage(r) {
  if (r.meta) setMeta(r);
  S.version = r.version; S.all.count = r.all;
  if (S.byId.size > 3000) S.byId = new Map();
  S.items = r.items.map(prepRow);
  for (const j of S.items) S.byId.set(j.id, j);
  S.total = r.total; S.page = r.page; S.pages = r.pages; S.sortKey = r.sort;
  S.counts = toMaps(r.counts); S.tiles = r.tiles; S.groups = r.groups ? new Map(r.groups) : null; S.buckets = r.buckets; S.srv = r.search;
  // the search runs on the server; here it only works out what to highlight in the rows of this page
  Search.index(S.items);
  S.sr = S.srv && S.f.q.trim() ? Search.run(S.f.q) : null;
  S.ready = true;
}
const srcName = (key) => shortCo((S.srcByKey.get(key) || {}).name || key);

// ═════════════ fuzzy search ═════════════
/* Index: every word of title / tags / org / company / location goes into one small vocabulary (about 1k words for
   2k postings). A query term is scored once against the vocabulary (exact > prefix > substring; edit distance only
   when the term matches nothing as typed), then postings are scored by lookup. Terms are AND-ed in any order. */
function makeSearch() {
  const W = [1, 0.8, 0.78, 0.78, 0.55];                 // title, tags, org, company, location
  const TOK = /[\p{L}\p{N}]+(?:[&'.][\p{L}\p{N}]+)*[+#]*/gu;
  const STOP = new Set(["and", "of", "the", "for", "to", "in", "at", "a", "an"]);
  const normTok = (s) => s.normalize("NFKC").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
  const pre = (s) => String(s || "").replace(/[’‘]/g, "'");
  const toks = (text) => { const out = []; for (const m of pre(text).matchAll(TOK)) out.push([m.index, m[0], normTok(m[0])]); return out; };
  // Abbreviations and Chinese keywords → words that actually occur in (English) postings.
  const ALIAS = {
    swe: ["software engineer"], sde: ["software development engineer", "software engineer"], mle: ["machine learning engineer"],
    pm: ["product manager", "program manager", "project manager"], tpm: ["technical program manager"], pmm: ["product marketing manager"],
    ds: ["data scientist", "data science"], da: ["data analyst"], de: ["data engineer"], ae: ["account executive"], am: ["account manager"],
    csm: ["customer success manager"], tam: ["technical account manager"], sa: ["solutions architect"], se: ["solutions engineer", "software engineer"],
    fe: ["frontend", "front end"], be: ["backend", "back end"], ml: ["machine learning"], sr: ["senior"], jr: ["junior"], mgr: ["manager"],
    bd: ["business development"], hr: ["people", "human resources"], gtm: ["go to market"], fullstack: ["full stack"], frontend: ["front end"], backend: ["back end"],
    "实习": ["intern"], "实习生": ["intern"], "应届": ["graduate"], "校招": ["graduate", "campus"], "工程师": ["engineer"], "软件": ["software"], "开发": ["developer", "engineer"],
    "前端": ["frontend", "front end"], "后端": ["backend", "back end"], "全栈": ["fullstack", "full stack"], "算法": ["algorithm", "algo"], "数据": ["data"],
    "分析": ["analyst", "analytics"], "分析师": ["analyst"], "科学家": ["scientist"], "产品": ["product"], "产品经理": ["product manager"], "经理": ["manager"],
    "设计": ["design"], "设计师": ["designer"], "运营": ["operations"], "销售": ["sales"], "市场": ["marketing"], "营销": ["marketing"], "财务": ["finance"],
    "法务": ["legal"], "人力": ["people", "hr"], "研究": ["research"], "研究员": ["researcher", "research scientist"], "安全": ["security"], "测试": ["test", "qa"],
    "机器学习": ["machine learning", "ml"], "人工智能": ["ai"], "大模型": ["llm"], "推荐": ["recommendation"], "搜索": ["search"], "广告": ["ads"], "支付": ["payment"],
    "风控": ["risk"], "合规": ["compliance"], "客服": ["customer"], "客户": ["customer"], "解决方案": ["solution"], "架构师": ["architect"], "总监": ["director"],
    "负责人": ["lead", "head"], "高级": ["senior"], "资深": ["senior", "staff"], "初级": ["junior", "associate"], "新加坡": ["singapore"], "远程": ["remote"],
    "游戏": ["game"], "电商": ["commerce"], "云": ["cloud"], "谷歌": ["google"], "亚马逊": ["amazon"], "腾讯": ["tencent"], "英伟达": ["nvidia"], "字节": ["tiktok"],
    "抖音": ["tiktok"], "虾皮": ["shopee"], "冬海": ["sea"],
  };
  const CJK = /[\u3400-\u9fff]/;
  const cjkKeys = Object.keys(ALIAS).filter((k) => CJK.test(k)).sort((a, b) => b.length - a.length);

  let vocab = new Map(), words = [], freq = [], jobs = [], cache = new Map();
  const wid = (w) => { let i = vocab.get(w); if (i === undefined) { i = words.length; words.push(w); freq.push(0); vocab.set(w, i); } freq[i]++; return i; };
  const ids = (text) => toks(text).map((t) => wid(t[2]));

  function index(list) {
    vocab = new Map(); words = []; freq = []; cache = new Map(); jobs = list;
    for (const j of list) {
      const tt = toks(j.title);
      const s = { f: [tt.map((t) => wid(t[2])), ids(j.tags.concat(j._aitags).join(" ")), ids(j._org), ids(j._co + " " + j.source), ids(j._locs.join(" "))], init: "", initTok: [], compact: "", cOff: [] };
      tt.forEach((t, i) => {
        s.cOff.push(s.compact.length); s.compact += t[2];
        if (/^[a-z]/.test(t[2]) && !STOP.has(t[2])) { s.init += t[2][0]; s.initTok.push(i); }
      });
      j._s = s;
    }
  }

  // optimal string alignment distance (insert / delete / substitute / swap neighbours), capped at max
  function osa(a, b, max) {
    const n = a.length, m = b.length;
    if (Math.abs(n - m) > max) return max + 1;
    let p2 = new Array(m + 1), p1 = new Array(m + 1), cur = new Array(m + 1);
    for (let j = 0; j <= m; j++) p1[j] = j;
    for (let i = 1; i <= n; i++) {
      cur[0] = i; let best = i;
      for (let j = 1; j <= m; j++) {
        let v = Math.min(p1[j] + 1, cur[j - 1] + 1, p1[j - 1] + (a.charCodeAt(i - 1) === b.charCodeAt(j - 1) ? 0 : 1));
        if (i > 1 && j > 1 && a.charCodeAt(i - 1) === b.charCodeAt(j - 2) && a.charCodeAt(i - 2) === b.charCodeAt(j - 1)) v = Math.min(v, p2[j - 2] + 1);
        cur[j] = v; if (v < best) best = v;
      }
      if (best > max) return max + 1;
      const t = p2; p2 = p1; p1 = cur; cur = t;
    }
    return p1[m];
  }
  // word id → [score, kind, start, length]; kind: x exact, p prefix, s substring, f fuzzy
  function direct(sub) {
    const key = "d:" + sub; let r = cache.get(key); if (r) return r;
    r = new Map(); const n = sub.length;
    const exactOnly = n === 1 || (n === 2 && vocab.has(sub));     // "ai", "ml", "go" are whole words, not prefixes
    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      if (w === sub) r.set(i, [1, "x", 0, n]);
      else if (exactOnly) continue;
      else if (w.startsWith(sub)) r.set(i, [0.9 - Math.min(0.12, (w.length - n) * 0.012), "p", 0, n]);
      else if (n >= 4) { const ix = w.indexOf(sub); if (ix > 0) r.set(i, [0.66, "s", ix, n]); }
    }
    if (cache.size > 400) cache.clear();
    cache.set(key, r); return r;
  }
  function fuzzy(sub) {
    const key = "f:" + sub; let r = cache.get(key); if (r) return r;
    r = new Map(); const n = sub.length, k = n >= 8 ? 2 : 1;
    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      if (n < 6 && w.charCodeAt(0) !== sub.charCodeAt(0) && !(w[0] === sub[1] && w[1] === sub[0])) continue;
      if (Math.abs(w.length - n) <= k) { const d = osa(sub, w, k); if (d <= k) { r.set(i, [0.62 - 0.12 * (d - 1), "f", 0, w.length]); continue; } }
      if (n >= 5 && w.length > n + 1) {                           // a typo in a word that is still being typed
        const d = Math.min(osa(sub, w.slice(0, n), 1), osa(sub, w.slice(0, n + 1), 1), osa(sub, w.slice(0, n - 1), 1));
        if (d <= 1) r.set(i, [0.5, "f", 0, Math.min(w.length, n)]);
      }
    }
    cache.set(key, r); return r;
  }
  function segCJK(t) {              // "高级工程师" → 高级 + 工程师 (longest dictionary match first)
    const out = []; let rest = t, lit = "";
    while (rest) {
      const k = cjkKeys.find((x) => rest.startsWith(x));
      if (k) { if (lit) { out.push(lit); lit = ""; } out.push(k); rest = rest.slice(k.length); } else { lit += rest[0]; rest = rest.slice(1); }
    }
    if (lit) out.push(lit);
    return out;
  }
  function parse(q) {
    const raw = toks(String(q || "").replace(/([\u3400-\u9fff]+)/g, " $1 ")).map((t) => t[2]);
    const terms = [];
    for (const t of raw) for (const x of CJK.test(t) ? segCJK(t) : [t]) if (!terms.includes(x)) terms.push(x);
    return terms.slice(0, 8);
  }

  // "front end" / "open ai" → frontend / openai when the joined word exists (the two words, adjacent, still match)
  function mergePairs(list) {
    const out = [];
    for (let i = 0; i < list.length; i++) {
      const a = list[i], b = list[i + 1];
      if (b !== undefined && /^[a-z]+$/.test(a) && /^[a-z]+$/.test(b)) {
        const joined = a + b, last = i + 2 === list.length;
        if (vocab.has(joined) || (last && joined.length >= 6 && !vocab.has(b) && words.some((w) => w.startsWith(joined)))) { out.push({ t: joined, pair: [a, b] }); i++; continue; }
      }
      out.push({ t: a });
    }
    return out;
  }
  function run(q) {
    const list = parse(q);
    if (!list.length) return null;
    const T = mergePairs(list).map(({ t, pair }) => {
      const alts = [[t]].concat(pair ? [pair] : [], (ALIAS[t] || []).map((a) => a.split(" "))).map((subs) => ({ subs, maps: subs.map(direct) }));
      const alpha = /^[a-z]+$/.test(t);
      const term = { t, alts, fuzzy: false, fixed: [], acr: alpha && t.length >= 3 && t.length <= 6 && !vocab.has(t) };
      let any = alts.some((a) => a.maps.every((m) => m.size > 0));
      if (!any && term.acr) any = jobs.some((j) => j._s.init.includes(t));
      if (!any && t.length >= 5) any = jobs.some((j) => j._s.compact.includes(t));
      if (!any && t.length >= 4 && !/^\d+$/.test(t) && !CJK.test(t)) {     // nothing matches as typed → tolerate typos
        const m = fuzzy(t);
        if (m.size) {
          term.fuzzy = true; alts[0].maps = [m];
          term.fixed = [...m.entries()].sort((a, b) => b[1][0] - a[1][0] || freq[b[0]] - freq[a[0]]).slice(0, 3).map((e) => words[e[0]]);
        }
      }
      return term;
    });
    const hits = new Map();
    for (const j of jobs) {
      const s = j._s, m = []; let sum = 0, inTitle = 0;
      for (const term of T) {
        let best = null;
        const take = (score, rec) => { if (!best || score > best.s) { rec.s = score; best = rec; } };
        for (let ai = 0; ai < term.alts.length; ai++) {
          const alt = term.alts[ai];
          if (alt.maps.length === 1) {
            const map = alt.maps[0];
            if (map.size) for (let f = 0; f < 5; f++) {
              const a = s.f[f];
              for (let p = 0; p < a.length; p++) {
                const h = map.get(a[p]);
                if (h) take(h[0] * W[f] * (ai ? 0.95 : 1) + (f === 0 && p === 0 ? 0.03 : 0), { a: ai, k: "w", f });
              }
            }
          } else {                                            // alias phrase: consecutive words in the title
            const a = s.f[0], n = alt.maps.length;
            for (let p = 0; p + n <= a.length; p++) {
              let sc = 1, ok = true;
              for (let i = 0; i < n && ok; i++) { const h = alt.maps[i].get(a[p + i]); if (!h || h[1] === "s") ok = false; else sc = Math.min(sc, h[0]); }
              if (ok) { take(sc * 0.95, { a: ai, k: "p", f: 0, pos: p, n }); break; }
            }
          }
        }
        if (!term.fuzzy) {
          let p;
          if (term.acr && (!best || best.s < 0.7) && (p = s.init.indexOf(term.t)) >= 0) take(0.7, { a: 0, k: "a", f: 0, pos: p });
          if (term.t.length >= 5 && (!best || best.s < 0.66) && (p = s.compact.indexOf(term.t)) >= 0) take(0.66, { a: 0, k: "j", f: 0, pos: p });
        }
        if (!best) { m.length = 0; break; }
        m.push(best); sum += best.s; if (best.f === 0) inTitle++;
      }
      if (m.length) hits.set(j.id, { s: sum / T.length + (inTitle === T.length ? 0.12 : 0) - Math.min(0.06, s.f[0].length * 0.003), m });
    }
    return { q, terms: T, hits, raw: list };
  }

  // Character ranges to highlight in the fields a row displays, plus tags that explain an otherwise invisible match.
  function marks(j, hit, sr) {
    const out = { title: [], org: [], co: [], loc: [], tags: [] };
    const texts = [[0, "title", j.title], [2, "org", j._orgShow], [3, "co", j._co], [4, "loc", j._loc]].map(([f, key, text]) => [f, key, toks(text)]);
    const rng = (t, h) => (t[1].length === t[2].length ? [t[0] + h[2], t[0] + h[2] + h[3], h[1] === "f"] : [t[0], t[0] + t[1].length, h[1] === "f"]);
    sr.terms.forEach((term, ti) => {
      const m = hit.m[ti], alt = term.alts[m.a], tt = texts[0][2];
      let seen = 0;
      if (m.k === "w") {
        const map = alt.maps[0];
        for (const [, key, list] of texts) for (const t of list) { const h = map.get(vocab.get(t[2])); if (h) { out[key].push(rng(t, h)); seen++; } }
        if (!seen) for (const tag of j.tags.concat(j._aitags)) if (toks(tag).some((t) => map.has(vocab.get(t[2]))) && !out.tags.includes(tag)) out.tags.push(tag);
      } else if (m.k === "p") {
        for (let i = 0; i < m.n; i++) { const t = tt[m.pos + i], h = t && alt.maps[i].get(vocab.get(t[2])); if (h) out.title.push(rng(t, h)); }
      } else if (m.k === "a") {
        for (let i = 0; i < term.t.length; i++) { const t = tt[j._s.initTok[m.pos + i]]; if (t) out.title.push([t[0], t[0] + 1, false]); }
      } else if (m.k === "j") {
        const end = m.pos + term.t.length;
        tt.forEach((t, i) => { const a = j._s.cOff[i], b = a + t[2].length; if (a < end && b > m.pos) out.title.push([t[0], t[0] + t[1].length, false]); });
      }
    });
    return out;
  }
  // Highlight query words inside free text (summary): word-prefix matches, the way the server's full-text search matches.
  function markText(text, sr) {
    if (!sr) return esc(text);
    const want = sr.raw.filter((t) => t.length >= 2);
    const ranges = [];
    for (const t of toks(text)) if (t[1].length === t[2].length) { const w = want.find((x) => t[2].startsWith(x)); if (w) ranges.push([t[0], t[0] + w.length, false]); }
    return hl(text, ranges);
  }
  return { index, run, marks, markText, parse, size: () => words.length };
}
const Search = makeSearch();

// ═════════════ filters ⇄ URL ═════════════
function encodeFilters(f) {
  const out = [];
  for (const k of Object.keys(DEF)) if (f[k] !== DEF[k] && f[k] !== "") out.push(k + "=" + encodeURIComponent(f[k]));
  for (const k of ARR) {
    if (k === "country" && f[k].length === DEF_COUNTRY.length && DEF_COUNTRY.every((c) => f[k].includes(c))) continue;
    if (k === "country" && !f[k].length) out.push("country=*");
    else if (f[k].length) out.push(k + "=" + f[k].map(encodeURIComponent).join(","));
  }
  return out.join("&");
}
function decodeFilters(query) {
  const f = freshFilters(), dec = (s) => { try { return decodeURIComponent(s.replace(/\+/g, " ")); } catch (e) { return s; } };
  for (const kv of String(query || "").split("&")) {
    if (!kv) continue;
    const i = kv.indexOf("="), k = dec(i < 0 ? kv : kv.slice(0, i)), raw = i < 0 ? "" : kv.slice(i + 1);
    if (ARR.includes(k)) f[k] = raw.split(",").map(dec).filter((v, n, a) => v !== "" && a.indexOf(v) === n);
    if (k === "country" && f.country.includes("*")) f.country = [];
    else if (k in DEF) f[k] = dec(raw);
    else if (k === "years_max" && /^\d+$/.test(raw)) f.years = YEARS.map((y) => y[0]).filter((b) => b === "na" || parseInt(b, 10) <= +raw);   // old bookmarks
    else if (k === "remote" && raw === "1") f.workplace = ["remote"];                                                                           // old bookmarks
  }
  if (!STATUS.some((s) => s[0] === f.status)) f.status = "open";
  if (!/^\d+(\.\d+)?$/.test(f.posted_days)) f.posted_days = "";
  if (!/^\d+(\.\d+)?$/.test(f.found_days)) f.found_days = "";
  f.tag_mode = f.tag_mode === "all" ? "all" : "any"; f.group = f.group === "company" ? "company" : "";
  if (!SORTS.some((s) => s[0] === f.sort)) f.sort = "";
  if (!/^\d+$/.test(f.page) || +f.page < 2) f.page = "";
  if (f.stage.includes("all")) f.stage = STAGE_KEYS.slice();
  else if (f.stage.includes("marked")) f.stage = MARKED.slice();
  f.stage = f.stage.filter((s) => STAGE_KEYS.includes(s));
  const salaryKeys = SALARY.concat(SALARY_B).map((s) => s[0]);
  f.salary = f.salary.map((s) => (s === "1" || s === "has" ? "stated" : s)).filter((s, n, a) => salaryKeys.includes(s) && a.indexOf(s) === n);   // "has" = old name
  f.employment = f.employment.filter((v) => EMPLOYMENT[v]); f.workplace = f.workplace.filter((v) => WORKPLACE[v]); f.review = f.review.filter((v) => REVIEW[v]);
  f.family = f.family.filter((v) => FAMILY_F[v]);
  if (!/^\d+$/.test(f.resume)) f.resume = "";
  f.fit = f.resume ? f.fit.filter((v) => FIT[v]) : [];
  return f;
}
// the order used when none is chosen: a resume's list opens best fit first (listing.py does the same), a search by relevance
const defSort = (f = S.f) => (f.resume ? "fit" : f.q.trim() ? "relevance" : "posted");
const effSort = () => S.sortKey || S.f.sort || defSort();      // the server says which order it used
function labelOf(k, v) {
  switch (k) {
    case "source": return srcName(v);
    case "org": return v || "（未注明）";
    case "country": return countryName(v);
    case "level": return LEVELS[v] || v;
    case "years": return (YEARS.find((y) => y[0] === v) || [0, v])[1];
    case "salary": return (SALARY.concat(SALARY_B).find((y) => y[0] === v) || [0, v])[1];
    case "degree": return DEGREES[v] || v;
    case "stage": return STAGE_NAME[v] || v;
    case "employment": return EMPLOYMENT[v] || v;
    case "family": return FAMILY_F[v] || v;
    case "workplace": return WORKPLACE[v] || v;
    case "review": return REVIEW[v] || v;
    case "fit": return FIT[v] || v;
    default: return v;
  }
}
const GROUP_LABEL = { source: "公司", org: "部门", country: "地点", workplace: "办公", level: "级别", years: "经验", employment: "雇佣", family: "岗位", tag: "技能", salary: "薪资", degree: "学历",
  review: "AI 审核", stage: "标记", fit: "适配度" };
function activeList(f = S.f) {
  const a = [];
  if (f.resume) a.push({ k: "resume", g: "简历", label: window.JT_RESUME ? JT_RESUME.name(f.resume) : "#" + f.resume, title: "按这份简历显示适配度；点 × 退出" });
  if (f.q.trim()) a.push({ k: "q", g: "搜索", label: f.q.trim() });
  if (f.status !== "open") a.push({ k: "status", g: "状态", label: f.status === "closed" ? "已下架" : "全部（含已下架）" });
  if (f.posted_days) a.push({ k: "posted_days", g: "发布", label: f.posted_days === "1" ? "24 小时内" : `${f.posted_days} 天内` });
  if (f.found_days) a.push({ k: "found_days", g: "新发现", label: f.found_days === "1" ? "24 小时内" : `${f.found_days} 天内` });
  const many = (k) => {                        // one chip per value, unless that would flood the bar
    const vals = f[k], g = GROUP_LABEL[k], all = k === "source" ? S.all.sources || [] : [];
    if (!vals.length) return;
    const names = vals.map((v) => labelOf(k, v)).join("、");
    if (k === "source" && vals.length > all.length / 2 && vals.length < all.length) a.push({ k, g, label: "除 " + all.filter((x) => !vals.includes(x)).map(srcName).join("、") + " 外", title: names });
    else if (k === "stage" && vals.length === STAGE_KEYS.length) a.push({ k, g, label: "全部（含不感兴趣）" });
    else if (k === "stage" && vals.length === MARKED.length && MARKED.every((s) => vals.includes(s))) a.push({ k, g, label: "已标记（任意阶段）" });
    else if (vals.length > 3) a.push({ k, g, label: `已选 ${vals.length} 项`, title: names });
    else for (const v of vals) a.push({ k, v, g, label: labelOf(k, v) });
  };
  ["fit", "source", "org", "country", "workplace", "level", "years", "employment", "family", "tag", "salary", "degree", "review", "stage"].forEach(many);
  if (f.tag_mode === "all" && f.tag.length > 1) a.push({ k: "tag_mode", g: "技能", label: "需全部命中" });
  return a;
}
function removeFilter(k, v) {
  if (ARR.includes(k)) S.f[k] = v === undefined ? [] : S.f[k].filter((x) => x !== v); else S.f[k] = DEF[k];
  if (k === "q") { $("#q").value = ""; }
  if (k === "resume") { S.f.fit = []; if (S.f.sort === "fit") S.f.sort = ""; }
}

// ═════════════ the current page ═════════════
/* Filtering, search, facet counts, sorting and grouping happen on the server (jobtracker/listing.py, the same rules
   this page used to apply in the browser). A page comes with the separator label of each row (j._b) and the size of
   each separator / company group in the whole result, so the list looks the same as when everything was loaded. */
function buildView() {
  const v = [];
  if (S.f.group === "company") {
    let last = null;
    for (const j of S.items) {
      if (j.source !== last) { last = j.source; v.push({ t: "g", k: j.source, n: (S.groups && S.groups.get(j.source)) || 0, open: !S.ui.gclosed.has(j.source) }); }
      if (!S.ui.gclosed.has(j.source)) v.push({ t: "r", j });
    }
  } else {
    const bk = S.buckets || {}, many = Object.keys(bk).length > 1;
    let last = null;
    for (const j of S.items) {
      if (j._b !== undefined && j._b !== last) { if (j._b && many) v.push({ t: "sep", label: j._b, n: bk[j._b] || 0 }); last = j._b; }
      v.push({ t: "r", j });
    }
  }
  S.view = v;
  S.nav = v.filter((x) => x.t === "r").map((x) => x.j.id);
}
const pageSize = () => (PAGE_SIZES.includes(+P.ps) ? +P.ps : 50);
const listQuery = (f = S.f, extra = []) => [encodeFilters(f), "page_size=" + pageSize()].concat(extra).filter(Boolean).join("&");

// ═════════════ rendering: sidebar ═════════════
const TILES = [["open", "在招职位", {}], ["p1", "24h 新发布", { posted_days: "1" }], ["p7", "7 天内发布", { posted_days: "7" }],
  ["found", "24h 新发现", { found_days: "1", sort: "found" }], ["closed7", "7 天内下架", { status: "closed" }], ["marked", "我的标记", null]];
function buildSide() {
  const groups = GROUPS.map(([k, label, open]) => {
    const isOpen = k in P.open ? P.open[k] : !!open;
    return `<section class="fg${isOpen ? " open" : ""}" data-g="${k}"><div class="fh"><button class="ft" aria-expanded="${isOpen}">${I.chev}<span>${label}</span><span class="fn"></span><span class="fsum"></span></button><span class="fa"></span></div>
      <div class="fb">${k === "org" ? '<input class="mini" type="search" placeholder="在部门里查找…" aria-label="在部门里查找">' : ""}<div class="fbi"></div></div></section>`;
  }).join("");
  $("#side").innerHTML = `<div class="side-head">筛选<button class="ib" data-side-close title="关闭">${I.x}</button></div>
    <div class="tiles" id="tiles"></div>${groups}
    <div class="reset"><button class="btn" data-fa="reset">重置全部筛选</button></div>
    <div class="side-foot"><button class="btn" data-fa="reset">重置</button><button class="btn primary" data-side-close>查看 <span id="sheetN"></span> 个职位</button></div>`;
}
function sameFilters(over) {
  const a = { ...freshFilters(), resume: S.f.resume, ...over }, b = S.f;
  return Object.keys(DEF).every((k) => k === "group" || k === "page" || a[k] === b[k]) && ARR.every((k) => a[k].length === b[k].length && a[k].every((v) => b[k].includes(v)));
}
function renderSide() {
  if (!S.ready) return;
  const f = S.f, C = S.counts, side = $("#side");
  const act = document.activeElement, keep = act && side.contains(act) && act.dataset && act.dataset.k ? [act.dataset.k, act.dataset.v] : null;
  const T = S.tiles;
  $("#tiles").innerHTML = TILES.map(([k, label, over], i) => `<button class="tile${over && sameFilters(over) ? " on" : ""}" data-tile="${i}"><b>${nf(T[k])}</b><span>${label}</span></button>`).join("");

  const max = (m) => Math.max(1, ...m.values());
  const ops = (k, items, mx) => items.map((it) => {
    const on = f[k].includes(it.v);
    return `<label class="op${on ? " on" : ""}${it.n ? "" : " zero"}" style="--p:${Math.round((it.n / mx) * 100)}%"${it.title ? ` title="${esc(it.title)}"` : ""}>
      <input type="checkbox" data-k="${k}" data-v="${esc(it.v)}"${on ? " checked" : ""}>${it.color ? `<i class="dot" style="--c:${it.color}"></i>` : ""}${it.st ? `<i class="dot" data-st="${it.st}" style="--c:var(--sc)"></i>` : ""}
      <span class="ol">${esc(it.label)}${it.hint ? `<small>${esc(it.hint)}</small>` : ""}</span><span class="oc">${nf(it.n)}</span></label>`;
  }).join("");
  const chips = (k, items, single) => items.map((it) => {
    const on = single ? f[k] === it.v : f[k].includes(it.v);
    return `<button class="chip${on ? " on" : ""}${it.n ? "" : " zero"}" data-k="${k}" data-v="${esc(it.v)}" aria-pressed="${on}">${esc(it.label)}<span class="cc">${nf(it.n)}</span></button>`;
  }).join("");
  const body = {}, badge = {}, sum = {}, acts = {};
  const clearBtn = (g) => `<button class="lk" data-fa="clear:${g}">清除</button>`;

  // resume fit (only with ?resume=<id>)
  const CFT = C.fit || new Map();
  body.fit = f.resume ? `<div class="cs">${chips("fit", Object.keys(FIT).filter((v) => CFT.get(v) || f.fit.includes(v)).map((v) => ({ v, label: FIT[v], n: CFT.get(v) || 0 })))}</div><p class="hint">本地模型按这份简历给每个职位的判断。“规则排除”是年限、级别、实习、校招、管理岗或岗位大类不在你的规则内；“未匹配”是新职位（审核完后下一轮补上）或没有职位描述的职位。<a href="#resumes">管理简历</a></p>` : "";
  badge.fit = f.fit.length; sum.fit = f.fit.map((v) => FIT[v]).join("、");
  // time
  body.time = `<div class="cs">${chips("posted_days", POSTED.map(([v, l]) => ({ v, label: l, n: C.posted.get(v) || 0 })), true)}</div>
    <div class="sub">首次发现（适合没有发布时间的 Sea、Garena）</div><div class="cs">${chips("found_days", FOUND.map(([v, l]) => ({ v, label: l, n: C.found.get(v) || 0 })), true)}</div>`;
  badge.time = (f.posted_days ? 1 : 0) + (f.found_days ? 1 : 0);
  sum.time = [f.posted_days && `${f.posted_days === "1" ? "24 小时" : f.posted_days + " 天"}内发布`, f.found_days && `${f.found_days === "1" ? "24 小时" : f.found_days + " 天"}内发现`].filter(Boolean).join("，");
  // company
  body.source = `<div class="ops">${ops("source", S.all.sources.map((k) => ({ v: k, label: srcName(k), n: C.source.get(k) || 0, color: coColor(k) })), max(C.source))}</div>`;
  badge.source = f.source.length; sum.source = f.source.map(srcName).join("、");
  acts.source = `<button class="lk" data-fa="invert:source" title="选中当前没选的公司（用来排除某几家）">反选</button>`;
  // org
  let orgs = [...C.org.entries()].map(([v, n]) => ({ v, n }));
  for (const v of f.org) if (!C.org.has(v)) orgs.push({ v, n: 0 });
  const oq = S.ui.orgQ.trim().toLowerCase();
  orgs = orgs.filter((o) => f.org.includes(o.v) || (o.n > 0 && (!oq || o.v.toLowerCase().includes(oq)))).sort((a, b) => b.n - a.n || a.v.localeCompare(b.v));
  const orgTotal = orgs.length, orgMax = Math.max(1, ...orgs.map((o) => o.n));
  if (!S.ui.orgAll && !oq) orgs = orgs.filter((o, i) => i < 10 || f.org.includes(o.v));
  body.org = (orgs.length ? `<div class="ops${S.ui.orgAll || oq ? " scroll" : ""}">${ops("org", orgs.map((o) => {
    const cos = S.all.orgCo.get(o.v);
    return { v: o.v, label: o.v || "（未注明）", n: o.n, hint: cos && cos.size === 1 ? [...cos][0] : cos ? `${cos.size} 家` : "", title: o.v };
  }), orgMax)}</div>` : `<p class="hint">没有匹配的部门</p>`) +
    (orgTotal > orgs.length ? `<button class="lk" data-fa="more:org" style="margin-top:6px">显示全部 ${orgTotal} 项</button>` : S.ui.orgAll && orgTotal > 10 ? `<button class="lk" data-fa="more:org" style="margin-top:6px">收起</button>` : "") +
    `<p class="hint">含义因公司而异：Google 是子品牌，Sea 是 Shopee / Monee，其他多为部门。</p>`;
  badge.org = f.org.length; sum.org = f.org.map((v) => v || "未注明").join("、");
  // level, years
  body.level = `<div class="cs">${chips("level", LEVEL_KEYS.map((v) => ({ v, label: LEVELS[v], n: C.level.get(v) || 0 })))}</div>`;
  badge.level = f.level.length; sum.level = f.level.map((v) => LEVELS[v]).join("、");
  body.years = `<div class="cs">${chips("years", YEARS.map(([v, l]) => ({ v, label: l, n: C.years.get(v) || 0 })))}</div>`;
  badge.years = f.years.length; sum.years = f.years.map((v) => labelOf("years", v)).join("、");
  // tags
  let tags = S.all.tags.slice();
  for (const t of f.tag) if (!tags.includes(t)) tags.push(t);
  const tagTotal = tags.length;
  if (!S.ui.tagAll) tags = tags.filter((t, i) => i < 14 || f.tag.includes(t));
  body.tag = `<div class="cs">${chips("tag", tags.map((v) => ({ v, label: v, n: C.tag.get(v) || 0 })))}${tagTotal > 14 ? `<button class="lk" data-fa="more:tag">${S.ui.tagAll ? "收起" : `全部 ${tagTotal} 个`}</button>` : ""}</div>`;
  badge.tag = f.tag.length; sum.tag = f.tag.join("、");
  acts.tag = `<span class="seg small" title="选了多个标签时：命中任意一个，还是必须全部命中"><button data-k="tag_mode" data-v="any" class="${f.tag_mode === "any" ? "on" : ""}">任一</button><button data-k="tag_mode" data-v="all" class="${f.tag_mode === "all" ? "on" : ""}">全部</button></span>`;
  // location
  const countries = [...C.country.entries()].map(([v, n]) => ({ v, n }));
  for (const v of f.country) if (!C.country.has(v)) countries.push({ v, n: 0 });
  countries.sort((a, b) => b.n - a.n || a.v.localeCompare(b.v));
  const opts = (k, map) => Object.keys(map).filter((v) => C[k].get(v) || f[k].includes(v) || v !== "none" && v !== "invalid").map((v) => ({ v, label: map[v], n: C[k].get(v) || 0 }));
  body.loc = `<div class="sub">办公方式</div><div class="cs" style="margin-bottom:10px">${chips("workplace", opts("workplace", WORKPLACE))}</div>
    <div class="sub">国家 / 地区</div><div class="ops scroll">${ops("country", countries.map((c) => ({ v: c.v, label: countryName(c.v), hint: c.v, n: c.n })), max(C.country))}</div>
    <p class="hint">抓取含新加坡的职位；部分公司（公开接口一次给出全部国家的：Greenhouse、Ashby、Lever 等）也抓美国职位。列表默认只显示新加坡，在这里可加选美国或其他地点。</p>`;
  badge.loc = f.country.length + f.workplace.length; sum.loc = f.workplace.map((v) => WORKPLACE[v]).concat(f.country.map(countryName)).join("、");
  // job family (AI review); "只看技术类" = the families the salary estimate covers
  const CF = C.family || new Map();
  const fams = Object.keys(FAMILY_F).map((v) => ({ v, label: FAMILY_F[v], n: CF.get(v) || 0 })).filter((o) => o.n > 0 || f.family.includes(o.v)).sort((a, b) => (a.v === "none") - (b.v === "none") || b.n - a.n);
  body.family = (fams.length ? `<div class="cs">${chips("family", fams)}</div>` : "") + `<p class="hint">AI 审核按职位内容判断的岗位类别；“未分类”是还没审核到的职位。</p>`;
  badge.family = f.family.length; sum.family = f.family.map((v) => FAMILY_F[v]).join("、");
  acts.family = `<button class="lk" data-fa="tech:family" title="软件、硬件、数据科学、产品、设计、技术项目经理：薪资估算覆盖的岗位">只看技术类</button>`;
  // employment type
  body.employment = `<div class="cs">${chips("employment", opts("employment", EMPLOYMENT))}</div>`;
  badge.employment = f.employment.length; sum.employment = f.employment.map((v) => EMPLOYMENT[v]).join("、");
  // salary (stated in the posting, or an AI estimate)
  const hasSal = (C.salary.get("stated") || 0) + (C.salary.get("est") || 0) > 0 || f.salary.some((s) => s !== "none");
  body.salary = `<div class="cs">${chips("salary", SALARY.map(([v, l]) => ({ v, label: l, n: C.salary.get(v) || 0 })))}</div>` +
    (hasSal ? `<div class="sub">月薪上限（原币种；年薪按 12 个月折算）</div><div class="cs">${chips("salary", SALARY_B.map(([v, l]) => ({ v, label: l, n: C.salary.get(v) || 0 })))}</div>` : "") +
    `<p class="hint">职位大多不写薪资。“模型估算”按同公司同职级的薪资数据推算，列表里带“估”字；目前只覆盖技术类岗位，销售类和非技术岗位不估。</p>`;
  badge.salary = f.salary.length; sum.salary = f.salary.map((v) => labelOf("salary", v)).join("、");
  // AI review
  body.review = `<div class="cs">${chips("review", opts("review", REVIEW))}</div>
    <p class="hint">已审核的职位由 AI 对照原文核对过解析结果；空缺的字段由它补上，列表里带 ${AIM} 标记。<a href="#review">查看审核进度</a></p>`;
  badge.review = f.review.length; sum.review = f.review.map((v) => REVIEW[v]).join("、");
  // degree
  body.degree = `<div class="cs">${chips("degree", DEGREE_KEYS.filter((v) => C.degree.get(v) || f.degree.includes(v)).map((v) => ({ v, label: DEGREES[v], n: C.degree.get(v) || 0 })))}</div>`;
  badge.degree = f.degree.length; sum.degree = f.degree.map((v) => DEGREES[v]).join("、");
  // stage
  body.stage = `<div class="ops">${ops("stage", STAGE_KEYS.map((v) => ({ v, label: STAGE_NAME[v], n: C.stage.get(v) || 0, st: v })), max(C.stage))}</div>
    <p class="hint">不选时显示除“不感兴趣”以外的全部职位。<button class="lk" data-fa="marked">只看已标记</button> · <button class="lk" data-fa="allstages">全部（含不感兴趣）</button></p>`;
  badge.stage = f.stage.length; sum.stage = f.stage.length === STAGE_KEYS.length ? "全部" : f.stage.map((v) => STAGE_NAME[v]).join("、");
  // status
  body.status = `<div class="seg">${STATUS.map(([v, l]) => `<button data-k="status" data-v="${v}" class="${f.status === v ? "on" : ""}">${l}<span class="cc">${nf(C.status[v])}</span></button>`).join("")}</div>`;
  badge.status = f.status !== "open" ? 1 : 0; sum.status = (STATUS.find((s) => s[0] === f.status) || [])[1] || "";

  for (const sec of $$(".fg", side)) {
    const g = sec.dataset.g;
    sec.hidden = g === "fit" && !f.resume;
    $(".fbi", sec).innerHTML = body[g] || "";
    $(".fn", sec).textContent = badge[g] || "";
    $(".fsum", sec).textContent = sum[g] || "";
    $(".fa", sec).innerHTML = (acts[g] || "") + (badge[g] ? clearBtn(g) : "");
  }
  $("#sheetN").textContent = nf(S.total);
  if (keep) { const el = $$("[data-k]", side).find((x) => x.dataset.k === keep[0] && x.dataset.v === keep[1]); if (el) el.focus({ preventScroll: true }); }
}

// ═════════════ rendering: toolbar, chips, list ═════════════
function renderBar() {
  const act = activeList(), key = effSort(), q = S.f.q.trim();
  $("#activeN").textContent = act.length || "";
  $("#count").innerHTML = S.ready ? `<b>${nf(S.total)}</b><span class="u"> 个职位</span>${S.total !== S.all.count ? `<span class="no-m tot"> / 共 ${nf(S.all.count)}</span>` : ""}` : "加载中…";
  $("#sort").innerHTML = SORTS.map(([v, l]) => `<option value="${v}"${v === key ? " selected" : ""}${(v === "relevance" && !q) || (v === "fit" && !S.f.resume) ? " disabled" : ""}>${l}</option>`).join("");
  $("#groupBtn").classList.toggle("on", S.f.group === "company");
  $("#sumBtn").classList.toggle("on", !!P.sum);
  $("#sideBtn").classList.toggle("on", !isMobile() && !!P.side);
  $("#view-jobs").classList.toggle("noside", !P.side);
  let html = act.map((a, i) => `<span class="fc"${a.title ? ` title="${esc(a.title)}"` : ""}>${a.g ? `<i>${a.g}</i>` : ""}<span>${esc(a.label)}</span><button data-rm="${i}" title="移除这个条件" aria-label="移除 ${esc(a.label)}">${I.xs}</button></span>`).join("");
  if (S.srv) for (const t of S.srv.terms) if (t.fuzzy) html += `<span class="fc approx" title="没有职位包含“${esc(t.t)}”，已按最接近的词匹配">≈ ${esc(t.t)} → ${esc(t.fixed.join(" / "))}</span>`;
  if (act.some((a) => a.k !== "resume")) html += `<button class="lk" data-rm="all"${S.f.resume ? ' title="清除筛选条件，留在这份简历里"' : ""}>清除全部</button>`;
  $("#chips").innerHTML = html;
}
// "New" = posted (or, without a date, first found) in the last 3 days; a re-posted requisition is not new.
const isNew = (j) => j.status !== "closed" && !j.repost_of && (j._pt != null ? B.now() - j._pt < 3 * DAY : j._fresh && B.now() - j._ft < 3 * DAY);
// How trustworthy posted_at is: "source" (given by the site), "derived_id" (computed from the posting id, approximate) or
// "first_seen" (the site gives no date). Uses the backend's posted_at_basis when it sends one.
const postedBasis = (j) => j.posted_at_basis || (j.posted_at == null ? "first_seen" : APPROX_POSTED.has(j.source) ? "derived_id" : "source");
function whenHTML(j) {
  if (j.status === "closed") return `<div class="when" title="${j.closed_at ? "下架于 " + fmtDT(j.closed_at) : "已下架"}">下架 ${ago(j._ct) || ""}</div>`;
  const basis = postedBasis(j);
  if (j._pt != null && basis !== "first_seen") {
    const approx = basis === "derived_id";
    return `<div class="when${isNew(j) ? " new" : ""}" title="发布于 ${fmtDT(j.posted_at)}${approx ? "（该来源的发布时间由职位 ID 推算，是近似值）" : ""}">${approx ? "约 " : ""}${ago(j._pt)}</div>`;
  }
  return `<div class="when fs${isNew(j) ? " new" : ""}" title="来源不提供发布时间；首次发现于 ${fmtDT(j.first_seen)}">发现 ${ago(j._pt != null ? j._pt : j._ft)}</div>`;
}
const tagsHTML = (j, max = 99) => j.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("") +
  j._aitags.slice(0, max).map((t) => `<span class="tag ai" title="AI 审核提取的标签">${esc(t)}</span>`).join("");
// The one-line AI summary where a posting has been reviewed, otherwise the extractive summary from the parser.
const summaryHTML = (j) => (j._aisum ? `<p>${AIM} ${Search.markText(j._aisum, S.sr)}</p>` : j.summary ? `<p>${Search.markText(j.summary, S.sr)}</p>` : "");
function sumHTML(j) {
  const tags = tagsHTML(j, 6);
  return `<div class="sum">${summaryHTML(j)}${tags ? `<div class="tags">${tags}</div>` : ""}</div>`;
}
// Pay cell: what the posting states, or the AI estimate with an unmistakable "估" in front of it.
function payHTML(j) {
  const s = j._salary;
  if (!s) return "";
  const per = PERIOD[s.per] ? "/" + PERIOD[s.per] : "", text = per && j._salText.endsWith(per) ? esc(j._salText.slice(0, -per.length)) + `<span class="per">${per}</span>` : esc(j._salText);
  return `<span class="pay${s.basis === "est" || s.where ? " est" : ""}${s.per === "month" ? " mo" : ""}" title="${esc(salaryTitle(s))}">${payTag(s, "估")}${text}</span>`;
}
const RO_TITLE = "只读备机，不能修改";
function rowHTML(j) {
  const h = S.sr ? S.sr.hits.get(j.id) : null, mk = h ? Search.marks(j, h, S.sr) : null;
  const st = j._st, starOn = st !== "none" && st !== "hidden", pills = [], F = j._ai, ro = S.readonly ? " disabled" : "";
  if (j._fit && window.JT_RESUME) pills.push(JT_RESUME.pill(j._fit));
  if (j.status === "closed") pills.push('<span class="pill off">已下架</span>');
  if (j.repost_of) pills.push('<span class="pill" title="同一个招聘需求之前发布过，这是重新发布的职位">重发</span>');
  if (st !== "none" && st !== "starred") pills.push(`<span class="pill stg" data-st="${st}">${STAGE_NAME[st]}</span>`);
  if (j.note) pills.push(`<span class="pill nt" title="备注：${esc(j.note)}">${I.note}</span>`);
  if (j._emp === "contract" || j._emp === "temporary" || j._emp === "part_time" || (j._emp === "intern" && j._level !== 0)) pills.push(`<span class="pill" title="雇佣类型${F.emp ? "（AI 审核补充）" : ""}">${EMPLOYMENT[j._emp]}${F.emp ? AIM : ""}</span>`);
  if (j._wp === "remote" || j._wp === "hybrid") pills.push(`<span class="pill" title="办公方式${F.wp ? "（AI 审核补充）" : ""}">${WORKPLACE[j._wp]}${F.wp ? AIM : ""}</span>`);
  if (S.srv && j._body) pills.push('<span class="pill hit" title="标题、公司、部门、地点、标签都没有命中，但职位描述正文里有这些词">正文</span>');
  if (mk) for (const t of mk.tags.slice(0, 2)) pills.push(`<span class="pill hit" title="命中标签">#<mark>${esc(t)}</mark></span>`);
  const cls = (j.status === "closed" ? " off" : "") + (st === "hidden" ? " hid" : "") + (isNew(j) ? " new" : "") + (S.cur === j.id ? " cur" : "");
  const src = (ai) => (ai ? "AI 审核补充（解析结果为空）" : "按规则从职位描述推断");
  const pay = payHTML(j);            // rendered twice: at the right end of the title cell (one-line rows) and in the meta line (two-line rows)
  return `<div class="row${cls}" data-id="${j.id}" role="listitem">
<button class="rb star${starOn ? " on" : ""}" data-act="star" title="${S.readonly ? RO_TITLE : starOn ? "取消标记" : "收藏"}" aria-pressed="${starOn}"${ro}>${I.star}</button>
<div class="t"><a class="tt" href="#job/${j.id}">${hl(j.title, mk && mk.title)}</a>${pills.length ? `<span class="pills">${pills.join("")}</span>` : ""}${pay}</div>
<div class="m"><div class="ml"><div class="cw" title="${esc(j.company || "")}${j._org ? " · " + esc(j._org) + (F.org ? "（AI 审核补充）" : "") : ""}"><span class="co"><i class="dot" style="--c:${coColor(j.source)}"></i><span class="cn">${hl(j._co, mk && mk.co)}</span></span>${j._orgShow ? `<span class="og">${hl(j._orgShow, mk && mk.org)}${F.org ? AIM : ""}</span>` : ""}</div>
${pay}<div class="loc${j._locPlain ? " plain" : ""}" title="${esc(j._locs.join("\n"))}">${hl(j._loc, mk && mk.loc)}${j._locN ? `<span class="more">+${j._locN}</span>` : ""}</div>
<div class="lv" title="级别：${src(F.level)}">${j._level != null ? (LEVELS[j._level] || "") + (F.level ? AIM : "") : ""}</div><div class="yr" title="最低经验年限：${src(F.years)}">${j._years != null ? j._years + " 年+" + (F.years ? AIM : "") : ""}</div></div>${whenHTML(j)}</div>
<button class="rb hide" data-act="hide" title="${S.readonly ? RO_TITLE : st === "hidden" ? "恢复（取消不感兴趣）" : "不感兴趣（隐藏）"}"${ro}>${st === "hidden" ? I.undo : I.eyeOff}</button>${P.sum ? sumHTML(j) : ""}</div>`;
}
function itemHTML(it) {
  if (it.t === "r") return rowHTML(it.j);
  if (it.t === "sep") return `<div class="sep"><b>${esc(it.label)}</b><span>${nf(it.n)}</span></div>`;
  if (it.t === "g") return `<div class="gh${it.open ? " open" : ""}" data-g="${esc(it.k)}" title="点击折叠 / 展开">${I.chev}<i class="dot" style="--c:${coColor(it.k)}"></i><b>${esc(srcName(it.k))}</b><span>${nf(it.n)} 个</span><span class="grow"></span><button class="lk" data-only="${esc(it.k)}">只看这家</button></div>`;
  return "";
}
function renderList(keep) {
  const el = $("#list");
  hidePeek(); el.classList.toggle("sum", !!P.sum);
  if (!S.ready) { el.innerHTML = Array.from({ length: 14 }, (_, i) => `<div class="sk"><i style="width:${30 + ((i * 37) % 40)}%"></i><i style="width:12%;margin-left:auto"></i><i style="width:7%"></i></div>`).join(""); $("#foot").textContent = ""; return; }
  if (!S.view.length) {
    const q = S.f.q.trim(), n = activeList().length;
    el.innerHTML = `<div class="empty">${I.empty}<h3>没有符合条件的职位</h3><p>${q ? "试试更短的关键词，或者放宽筛选条件。" : n ? "放宽或清除一些筛选条件试试。" : "数据库里还没有职位。"}</p>
      ${q && n > 1 ? '<button class="btn" data-empty="q">只清除搜索词</button>' : ""}${n ? '<button class="btn primary" data-empty="all">清除全部条件</button>' : ""}</div>`;
    S.shown = 0; $("#foot").textContent = ""; return;
  }
  const end = Math.min(S.view.length, Math.max(CHUNK, keep || 0));
  let html = ""; for (let i = 0; i < end; i++) html += itemHTML(S.view[i]);
  el.innerHTML = html; S.shown = end;
  renderFoot();
}
function renderMore() {
  if (!S.ready || S.shown >= S.view.length) return false;
  const end = Math.min(S.view.length, S.shown + CHUNK);
  let html = ""; for (let i = S.shown; i < end; i++) html += itemHTML(S.view[i]);
  $("#list").insertAdjacentHTML("beforeend", html); S.shown = end;
  renderFoot(); return true;
}
// Keep rendering chunks while the end of the list is near the viewport (an observer alone only fires when that changes).
function fillList() {
  if (S.tab !== "jobs" || !S.ready || S.shown >= S.view.length) return;
  if ($("#foot").getBoundingClientRect().top < window.innerHeight + 900 && renderMore()) requestAnimationFrame(fillList);
}
function pagerNums(page, pages) {         // 1 … 4 5 [6] 7 8 … 20
  const want = new Set([1, pages, page - 2, page - 1, page, page + 1, page + 2]), out = [];
  for (let n = 1; n <= pages; n++) if (want.has(n)) { if (out.length && n - out[out.length - 1] > 1) out.push(0); out.push(n); }
  return out;
}
function renderFoot() {
  if (S.shown < S.view.length) { $("#foot").innerHTML = `<button class="btn" id="moreBtn">继续显示（这一页还有 ${nf(S.view.length - S.shown)} 行）</button>`; return; }
  const size = pageSize(), from = S.total ? (S.page - 1) * size + 1 : 0, to = Math.min(S.total, S.page * size);
  const hidden = S.f.group === "company" ? S.items.length - S.nav.length : 0;
  const nums = pagerNums(S.page, S.pages).map((n) => (n ? `<button class="pg${n === S.page ? " on" : ""}" data-pg="${n}"${n === S.page ? ' aria-current="page"' : ""}>${n}</button>` : '<span class="pg-gap">…</span>')).join("");
  $("#foot").innerHTML = `<div class="pager">
    <span class="pg-info">第 ${nf(from)}–${nf(to)} 个，共 ${nf(S.total)} 个${hidden ? `（这一页折叠了 ${nf(hidden)} 个）` : ""}</span>
    ${S.pages > 1 ? `<span class="pg-nav"><button class="pg prev" data-pg="${S.page - 1}"${S.page <= 1 ? " disabled" : ""} title="上一页" aria-label="上一页">${I.chev}</button><span class="pg-nums">${nums}</span><span class="pg-of">${S.page} / ${S.pages}</span><button class="pg next" data-pg="${S.page + 1}"${S.page >= S.pages ? " disabled" : ""} title="下一页" aria-label="下一页">${I.chev}</button></span>` : ""}
    <label class="pg-size">每页 <select id="pageSize" aria-label="每页显示多少个">${PAGE_SIZES.map((n) => `<option value="${n}"${n === pageSize() ? " selected" : ""}>${n}</option>`).join("")}</select> 个</label></div>`;
}
function goPage(n) {
  n = Math.max(1, Math.min(S.pages, n));
  if (n === S.page) return Promise.resolve();
  S.f.page = n > 1 ? String(n) : "";
  return update({ toList: true });
}
let listSeq = 0, listT = 0;
function update(opts = {}) {
  if (!opts.noHash) syncHash();
  if (!S.statsReady) { renderBar(); renderList(); return Promise.resolve(); }
  clearTimeout(listT);
  if (opts.debounce) return new Promise((done) => { listT = setTimeout(() => fetchPage(opts).then(done), opts.debounce); });
  return fetchPage(opts);
}
async function fetchPage(opts = {}) {
  const seq = ++listSeq, extra = S.metaVersion < 0 ? ["meta=1"] : [];
  $("#list").classList.add("busy");
  let r;
  try { r = await B.list(listQuery(S.f, extra)); } catch (e) {
    if (seq !== listSeq) return;
    $("#list").classList.remove("busy"); console.error(e);
    if (!S.ready) { $("#list").innerHTML = `<div class="empty">${I.empty}<h3>加载失败</h3><p>${esc(e.message)}</p><button class="btn primary" onclick="location.reload()">重试</button></div>`; $("#count").textContent = ""; }
    else toast("列表加载失败（" + e.message + "）", "重试", () => update({ keep: true, noScroll: true }));
    return;
  }
  if (seq !== listSeq) return;                                    // an older answer that arrived late
  $("#list").classList.remove("busy");
  ingestPage(r);
  if ((+S.f.page || 1) !== r.page) { S.f.page = r.page > 1 ? String(r.page) : ""; syncHash(); }   // the server clamps the page number
  if (r.version !== S.metaVersion) refreshMeta();
  buildView();
  renderSide(); renderBar(); renderList(opts.keep ? S.shown : 0);
  $("#markedCount").textContent = S.tiles.marked || "";
  if (opts.toList) { const top = $("#view-jobs").getBoundingClientRect().top + window.scrollY; if (window.scrollY > top) window.scrollTo(0, top); }
  else if (!opts.keep && !opts.noScroll && window.scrollY > 0) window.scrollTo(0, 0);
  fillList();
}
// The tag / department / company lists change only when the data does: fetched again then, without rows.
async function refreshMeta() {
  try { const r = await B.list("meta=1&page_size=1"); setMeta(r); renderSide(); } catch (e) { /* next time */ }
}

// ═════════════ hover peek ═════════════
let peekT = 0, peekId = null, peekWarm = 0;
function hidePeek() { clearTimeout(peekT); if (peekId != null) peekWarm = performance.now(); peekId = null; $("#peek").hidden = true; }
function showPeek(row, id) {
  const j = S.byId.get(id), el = $("#peek");
  if (!j || !row.isConnected) return;
  const tags = tagsHTML(j, 8), s = j._salary;
  el.innerHTML = `<div class="pk-h">${esc(j.title)}</div>${summaryHTML(j) || "<p>这个来源不提供职位描述，点开后到原始页面查看。</p>"}
    ${j._aisum && j.summary ? `<p class="pk-x">${Search.markText(j.summary, S.sr)}</p>` : ""}
    ${tags ? `<div class="tags">${tags}</div>` : ""}
    <div class="pk-m">${esc([j.company, j._org, j._locs.join(" / "), j._emp ? EMPLOYMENT[j._emp] : "", j._wp ? WORKPLACE[j._wp] : "", j._degree != null ? "最低学历 " + DEGREES[j._degree] : "",
      s ? (s.basis === "est" ? "估算薪资 " : "薪资 ") + j._salText : ""].filter(Boolean).join(" · "))}</div>`;
  el.hidden = false; peekId = id;
  const r = row.getBoundingClientRect(), lr = $("#list").getBoundingClientRect(), w = el.offsetWidth, h = el.offsetHeight;
  const left = Math.max(8, Math.min(lr.right - w - 40, window.innerWidth - w - 8));
  let top = r.bottom + 5; if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 5);
  el.style.left = left + "px"; el.style.top = top + "px";
}

// ═════════════ actions ═════════════
let toastT = 0;
function toast(msg, action, fn, ms = 6000) {
  const el = $("#toast");
  el.innerHTML = `<span>${esc(msg)}</span>${action ? `<button>${esc(action)}</button>` : ""}`;
  el.hidden = false; clearTimeout(toastT);
  const b = $("button", el); if (b) b.onclick = () => { el.hidden = true; fn(); };
  toastT = setTimeout(() => { el.hidden = true; }, ms);
}
// Stage / note changes show up at once; if the server refuses, the change is rolled back.
const RO_MSG = "这是只读备机，不能收藏、改阶段或写备注；请到主机上操作";
function saveState(id, patch) {
  const j = S.byId.get(id); if (!j) return Promise.resolve(false);
  if (S.readonly) { toast(RO_MSG, "", null, 4000); return Promise.resolve(false); }
  const before = { stage: j.stage, note: j.note, state_at: j.state_at };
  if ("stage" in patch) { j.stage = patch.stage || null; j.state_at = new Date(B.now()).toISOString(); }
  if ("note" in patch) j.note = patch.note || null;
  prepState(j); afterStateChange(id);
  return B.setState(id, patch).then(() => true, (e) => {
    Object.assign(j, before); prepState(j);
    if (e && e.readonly) { setReadonly(true); toast(RO_MSG, "", null, 5000); }          // the server says it is a standby after all
    else { toast("保存失败，已恢复原状（" + e.message + "）"); console.error(e); }
    afterStateChange(id);
    return false;
  });
}
let refreshT = 0;
function afterStateChange(id) {
  if (S.tab === "jobs") {
    // a posting marked "not interested" leaves the list at once (the server's stage filter would drop it next time anyway)
    const sel = S.f.stage;
    S.items = S.items.filter((j) => (sel.length ? sel.includes(j._st) : j._st !== "hidden"));
    buildView(); renderList(S.shown);
  }
  if (S.tab === "board") renderBoard();
  if (S.drawer && S.drawer.id === id) renderDrawerState();
  clearTimeout(refreshT);          // counts, tiles and hidden rows come from the server; ask again once the clicks settle
  refreshT = setTimeout(() => { if (S.tab === "jobs") update({ keep: true, noScroll: true, noHash: true }); else update({ noHash: true, noScroll: true }); }, 350);
}
function toggleStar(id) { const j = S.byId.get(id); if (!j) return; return saveState(id, { stage: j._st !== "none" && j._st !== "hidden" ? null : "starred" }); }
function toggleHide(id) {
  const j = S.byId.get(id); if (!j) return;
  const prev = j.stage || null;
  if (S.readonly || j._st === "hidden") return saveState(id, { stage: null });
  saveState(id, { stage: "hidden" });
  toast("已标记为不感兴趣", "撤销", () => saveState(id, { stage: prev }));
}
// The first 21 columns are the ones the old server-side export had. Values the parsed posting lacks are filled from the
// AI review (same rule as the list); salary_basis says whether a salary is stated in the posting or an AI estimate.
// Every posting of a result, page by page (CSV export; the test suite checks whole results with it).
async function fetchAll(f = S.f) {
  const rows = [];
  for (let page = 1; ; page++) {
    const r = await B.list([encodeFilters(Object.assign({}, f, { page: "" })), "page_size=500", "page=" + page].filter(Boolean).join("&"));
    for (const j of r.items) rows.push(prepRow(j));
    if (page >= r.pages) return rows;
  }
}
async function exportCSV() {
  if (!S.total) return toast("没有可导出的职位", "", null, 2500);
  toast(`正在导出 ${nf(S.total)} 个职位…`, "", null, 60000);
  let rows;
  try { rows = await fetchAll(); } catch (e) { return toast("导出失败（" + e.message + "）"); }
  const cols = ["id", "source", "title", "org", "locations_text", "countries", "remote", "level", "min_years", "degree", "salary_min", "salary_max", "salary_currency", "tags",
    "posted_at", "first_seen", "status", "stage", "note", "url", "summary",
    "employment_type", "workplace_type", "salary_period", "salary_basis", "salary_confidence", "requisition_id", "review_status", "ai_summary", "ai_tags", "job_family", "track", "std_level"];
  if (S.f.resume) cols.push("fit", "fit_score", "fit_reason");        // resume mode: that resume's fit for each posting
  const val = (j, c) => {
    const s = j._salary;
    switch (c) {
      case "org": return j._org;
      case "locations_text": return j._locs.length && !j.locations_text ? j._locs.join("; ") : j.locations_text;
      case "remote": return j._wp === "remote" ? 1 : 0;
      case "level": return j._level;
      case "min_years": return j._years;
      case "degree": return j._degree;
      case "salary_min": return s ? s.min : null;
      case "salary_max": return s ? s.max : null;
      case "salary_currency": return s ? s.cur : null;
      case "salary_period": return s ? s.per : null;
      case "salary_basis": return s ? (s.basis === "est" ? "estimated" : "stated") : null;
      case "salary_confidence": return s && s.conf != null ? s.conf : null;
      case "employment_type": return j._emp;
      case "workplace_type": return j._wp;
      case "requisition_id": return j.requisition_id || (j.ai && typeof j.ai.requisition_id === "string" ? j.ai.requisition_id : null);
      case "ai_summary": return j._aisum;
      case "ai_tags": return j._aitags;
      case "job_family": return j._fam === "none" ? null : j._fam;
      case "track": return j.ai && typeof j.ai.track === "string" ? j.ai.track : null;
      case "std_level": return j.ai && Number.isInteger(j.ai.std_level) ? j.ai.std_level : null;
      case "fit": return j._fit ? FIT[j._fit.fit] || j._fit.fit : null;
      case "fit_score": return j._fit && j._fit.score != null ? Math.round(j._fit.score) : null;
      case "fit_reason": { const f = j._fit || {}, bl = (f.blockers || [])[0]; return (f.fit === "excluded" && bl) || f.reason || bl || null; }
      default: return j[c];
    }
  };
  const cell = (v) => {
    v = Array.isArray(v) ? v.join("|") : v == null ? "" : String(v);
    if (/^[=+\-@\t\r]/.test(v)) v = "'" + v;                         // keep spreadsheets from reading posting text as a formula
    return /[",\r\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v;
  };
  const text = "\ufeff" + [cols.join(",")].concat(rows.map((j) => cols.map((c) => cell(val(j, c))).join(","))).join("\r\n") + "\r\n";
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  a.download = `jobs-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}.csv`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  toast(`已导出 ${nf(rows.length)} 个职位`, "", null, 2500);
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); } catch (e) {
    const t = document.createElement("textarea"); t.value = text; t.style.cssText = "position:fixed;opacity:0"; document.body.appendChild(t); t.select();
    try { document.execCommand("copy"); } catch (e2) { /* nothing more to try */ } t.remove();
  }
}

// ═════════════ detail drawer ═════════════
const EVENT_NAME = { new: "抓取入库", updated: "内容有更新", closed: "下架", reopened: "重新上架", stage: "标记变更" };
function openDrawer(id) {
  const j = S.byId.get(id);
  S.drawer = { id, d: null };
  hidePeek();
  const dr = $("#drawer");
  const pos = S.nav.indexOf(id), base = (S.page - 1) * pageSize(), first = pos === 0 && S.page <= 1, last = pos === S.nav.length - 1 && S.page >= S.pages;
  dr.innerHTML = `<div class="dh"><div class="dco">${j ? `<i class="dot" style="--c:${coColor(j.source)}"></i><b>${esc(j._co)}</b>${j._orgShow ? `<span>· ${esc(j._orgShow)}</span>` : ""}` : ""}</div>
      ${pos >= 0 ? `<span class="dpos">${nf(base + pos + 1)} / ${nf(S.total)}</span><button class="ib" data-d="prev" title="上一个 (k)"${first ? " disabled" : ""}>${I.up}</button><button class="ib" data-d="next" title="下一个 (j)"${last ? " disabled" : ""}>${I.down}</button>` : ""}
      <button class="ib" data-d="copy" title="复制这个职位在看板里的链接">${I.link}</button><button class="ib" data-d="close" title="关闭 (Esc)">${I.x}</button></div>
    <div class="db" id="db">${j ? drawerTop(j) : ""}<div id="djd"><div class="callout">正在加载职位详情…</div></div></div>`;
  dr.hidden = false; $("#mask").hidden = false;
  document.body.style.overflow = "hidden";
  if (j && S.tab === "jobs") setCur(id, false);
  B.detail(id).then((d) => {
    if (!S.drawer || S.drawer.id !== id) return;
    if (!d || d.error) throw new Error("not found");
    S.drawer.d = d;
    if (!j) { prep(d); d.company = d.source_name; d._co = shortCo(d.source_name || d.source); $("#db").insertAdjacentHTML("afterbegin", drawerTop(d)); $(".dco", dr).innerHTML = `<i class="dot" style="--c:${coColor(d.source)}"></i><b>${esc(d._co)}</b>`; }
    renderDrawerDetail();
  }).catch((e) => { if (S.drawer && S.drawer.id === id) $("#djd").innerHTML = `<div class="callout">详情加载失败（${esc(e.message)}）。可以直接打开原始页面查看。</div>`; });
}
function drawerTop(j) {
  const F = j._ai || {}, s = j._salary, m = (text, ai) => (text ? `<span>${esc(text)}${ai ? AIM : ""}</span>` : "");
  const meta = m(j._locs.join(" / ") || "地点未注明", F.loc) + m(j._wp ? WORKPLACE[j._wp] : "", F.wp) + m(j._emp && j._emp !== "full_time" ? EMPLOYMENT[j._emp] : "", F.emp) +
    m(j._level != null ? LEVELS[j._level] : "", F.level) + m(j._years != null ? `${j._years} 年以上经验` : "", F.years) +
    (s ? `<span class="${s.basis === "est" || s.where ? "pay est" : "pay"}" title="${esc(salaryTitle(s))}">${payTag(s, "估算")}${esc(j._salText)}</span>` : "") +
    m(j._pt != null && postedBasis(j) !== "first_seen" ? `${postedBasis(j) === "derived_id" ? "约 " : ""}${ago(j._pt)}发布` : `${ago(j._pt != null ? j._pt : j._ft)}首次发现`);
  return `<h2>${esc(j.title)}</h2><div class="dmeta">${meta}${j.status === "closed" ? '<span class="pill off">已下架</span>' : ""}${j.repost_of ? `<a class="pill" href="#job/${+j.repost_of}" title="打开之前那次发布">重新发布</a>` : ""}</div>
    <div class="dact" id="dact">${drawerActions(j, null)}</div>
    <div class="dlabel">我的标记${S.readonly ? `<span class="ro-hint">${I.lock}只读备机，不能修改</span>` : ""}</div><div class="stages" id="dstages"></div>
    <div class="notew"><textarea class="note" id="note" placeholder="${S.readonly ? "只读备机：这里不能写备注" : "备注（联系人、内推、面试进度…），离开输入框自动保存"}" aria-label="备注"${S.readonly ? " readonly" : ""}>${esc(j.note || "")}</textarea><span class="saved" id="saved"></span></div>`;
}
const drawerActions = (j, d) => `<a class="btn primary" href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener noreferrer">查看原始页面 ${I.ext}</a>` +
  (d && d.apply_url ? `<a class="btn" href="${esc(safeUrl(d.apply_url))}" target="_blank" rel="noopener noreferrer">去申请 ${I.ext}</a>` : "");
function renderDrawerState() {
  const id = S.drawer && S.drawer.id, j = S.byId.get(id) || (S.drawer && S.drawer.d), el = $("#dstages");
  if (!j || !el) return;
  el.innerHTML = STAGES.map(([k, l]) => `<button class="stg-b${j.stage === k ? " on" : ""}" data-st="${k}" data-stage="${k}" aria-pressed="${j.stage === k}"${S.readonly ? ` disabled title="${RO_TITLE}"` : ""}>${l}</button>`).join("");
}
// What the AI review said about this posting, field by field: corrections and additions with the sentence they rest on.
function aiValue(field, v) {
  if (v == null || v === "unknown" || v === "") return "—";
  if (field === "salary") return v.max ? salaryText({ min: v.min, max: v.max, cur: v.currency, per: v.period }) + (typeof v.confidence === "number" ? `（置信度 ${Math.round(v.confidence * 100)}%）` : "") : "—";
  if (field === "level") return LEVELS[AI_LEVEL[v]] || String(v);
  if (field === "degree") return DEGREES[AI_DEGREE[v]] || String(v);
  if (field === "employment_type") return EMPLOYMENT[v] || String(v);
  if (field === "workplace_type") return WORKPLACE[v] || String(v);
  if (field === "min_years") return `≥ ${v} 年`;
  return Array.isArray(v) ? v.join("、") : String(v);
}
function aiSectionHTML(d) {
  const all = Array.isArray(d.ai_fields) ? d.ai_fields : [];
  if (d.review_status !== "verified" || !all.length) return "";
  const order = Object.keys(AI_FIELD), rank = (f) => (order.indexOf(f.field) + 1 || 99);
  const shown = all.filter((f) => ["corrected", "filled", "stated"].includes(f.status)).sort((a, b) => rank(a) - rank(b));      // old reviews' pay guesses ("estimated") are no longer shown
  const same = all.filter((f) => f.status === "ok" && !["tags", "summary", "job_family", "track", "std_level"].includes(f.field)).length, unk = all.filter((f) => f.status === "unknown").length;
  const rows = shown.map((f) => {
    const st = f.status, used = f.accepted ? (st === "corrected" ? "未覆盖解析值" : st === "estimated" ? "仅作估算显示" : "已采用") : "未采用（引文在原文里没找到）";
    return `<tr class="${f.accepted ? "" : "rej"}"><td class="nw">${esc(AI_FIELD[f.field] || f.field)}</td><td class="nw"><span class="ai-st ${esc(st)}">${AI_STATUS[st] || esc(st)}</span></td>
      <td>${esc(aiValue(f.field, f.value))}${f.evidence ? `<q>${esc(f.evidence)}</q>` : ""}</td><td class="nw ai-use">${used}</td></tr>`;
  }).join("");
  return `<div class="sec"><h3>AI 审核${d.reviewed_at ? `<small>${fmtDT(d.reviewed_at)}${d.review_engine ? " · " + esc(d.review_engine) : ""}</small>` : ""}</h3>
    ${rows ? `<div class="tw"><table class="ai-t"><thead><tr><th>字段</th><th>结论</th><th>AI 给出的值 / 原文依据</th><th>处理</th></tr></thead><tbody>${rows}</tbody></table></div>` : ""}
    <p class="infer">${same ? `${same} 个字段与解析结果一致` : ""}${same && unk ? "，" : ""}${unk ? `${unk} 个字段原文没有提及` : ""}${same || unk ? "。" : ""}显示规则：来源给出的值优先；来源没有的由 AI 补上并带 ${AIM} 标记；“修正”只在这里列出，不覆盖原值；薪资估算来自薪资模型，不是 AI 审核给的。</p></div>`;
}
function renderDrawerDetail() {
  const d = S.drawer.d, j = S.byId.get(d.id) || d;
  $("#dact").innerHTML = drawerActions(j, d);
  renderDrawerState();
  const sec = (title, html) => (html ? `<div class="sec"><h3>${title}</h3><div class="html">${sanitize(html)}</div></div>` : "");
  if (!d._co) prep(d);                                     // the detail record gets the same effective values as a list row
  const F = d._ai || {}, s = d._salary, mark = (ai) => (ai ? AIM : ""), a = d.ai || {};
  const kv = [["公司", esc(d.source_name || j.company)], ["部门 / 子品牌", esc(d._org || "—") + mark(F.org)], ["级别", esc(d._level != null ? LEVELS[d._level] : "未知") + mark(F.level)],
    ["经验要求", esc(d._years != null ? `≥ ${d._years} 年` : "未注明") + mark(F.years)], ["最低学历", esc(d._degree != null ? DEGREES[d._degree] : "未注明") + mark(F.degree)],
    ["雇佣类型", esc(d._emp ? EMPLOYMENT[d._emp] : "未注明") + mark(F.emp)], ["办公方式", esc(d._wp ? WORKPLACE[d._wp] : "未注明") + mark(F.wp)],
    ["薪资", s ? esc(d._salText) + (s.basis === "est" ? " <small>模型估算</small>" : s.where ? ` <small>${esc(countryName(s.where))}的薪资，职位描述里没有写新加坡的</small>` : s.ai ? mark(1) : "") : "未注明"],
    ...(s && s.basis === "est" && s.why ? [["估算依据", esc(s.why.replace(/^估算依据：/, ""))]] : []),
    ...(s && s.also ? [["职位写明的薪资", `${esc(salaryText(s.also))} <small>${esc(countryName(s.also.where))}的薪资</small>`]] : []),
    ...(a.job_family && FAMILY[a.job_family] ? [["岗位大类", esc(FAMILY[a.job_family]) + (a.track === "management" ? "（管理路线）" : "") + AIM]] : []),
    ...(Number.isInteger(a.std_level) ? [["标准职级", `${a.std_level} · ${esc(STD_LEVEL[a.std_level] || "")}` + AIM]] : []),
    ["招聘编号", esc(d.requisition_id || "—")],
    ["发布时间", d.posted_at && postedBasis(d) !== "first_seen" ? fmtDT(d.posted_at) + (postedBasis(d) === "derived_id" ? "（约）" : "") : "来源未提供"], ["来源更新", fmtDT(d.updated_at)],
    ["首次发现", fmtDT(d.first_seen)], ["最近确认在招", fmtDT(d.last_seen)], ["状态", d.status === "open" ? "在招" : `已下架 ${d.closed_at ? fmtDT(d.closed_at) : ""}`],
    ["AI 审核", d.review_status === "verified" ? "已审核" + (d.reviewed_at ? " · " + fmtDT(d.reviewed_at) : "") : d.review_status === "invalid" ? "未通过" : "未审核"]];
  const hasJD = d.responsibilities || d.min_quals || d.pref_quals || d.about;
  const tags = tagsHTML(d);
  $("#djd").innerHTML = `${j._fit && window.JT_RESUME ? JT_RESUME.drawerSection(j._fit) : ""}${d._aisum ? `<p class="ai-sum" title="AI 审核写的一句话摘要">${AIM} ${esc(d._aisum)}</p>` : ""}
    ${tags ? `<div class="tags" title="实心：按规则提取；虚线：AI 审核提取。仅供参考">${tags}</div>` : ""}
    ${d.preview_note ? `<div class="callout">${esc(d.preview_note)}</div>` : ""}
    ${sec("职责 Responsibilities", d.responsibilities)}${sec("最低要求 Minimum qualifications", d.min_quals)}${sec("优先条件 Preferred qualifications", d.pref_quals)}
    ${sec(d.responsibilities ? "关于职位 About the job" : "职位描述 Job description", d.about)}${sec("补充说明", d.notes_html)}
    ${hasJD ? "" : '<div class="callout">这个来源只提供标题和类别，没有职位描述正文。请点上面的“查看原始页面”。</div>'}
    <div class="sec"><h3>详细信息</h3><div class="kv"><div class="kvi">${kv.map(([k, v]) => `<div><div class="k">${k}</div><div class="v">${v}</div></div>`).join("")}</div></div>
      <p class="infer">级别、经验年限和标签是按规则从职位描述里推断的；带 ${AIM} 的是解析为空、由 AI 审核补上的值。仅供参考。</p></div>
    ${aiSectionHTML(d)}
    <div class="sec"><h3>记录</h3><ul class="events">${(d.events || []).map((e) => `<li><time>${fmtDT(e.ts)}</time>${EVENT_NAME[e.kind] || esc(e.kind)}${e.kind === "stage" ? "：" + (STAGE_NAME[e.detail] || "清除") : e.detail && e.detail !== "initial" ? "（" + esc(e.detail) + "）" : e.detail === "initial" ? "（首次全量抓取）" : ""}</li>`).join("")}</ul></div>`;
}
function closeDrawerUI() {
  if ($("#drawer").hidden) return;
  flushNote();
  $("#drawer").hidden = true; $("#mask").hidden = true; S.drawer = null;
  document.body.style.overflow = "";
}
function flushNote() {
  const el = $("#note"), id = S.drawer && S.drawer.id, j = S.byId.get(id);
  if (!el || !j || (j.note || "") === el.value) return;
  saveState(id, { note: el.value }).then((ok) => { const s = $("#saved"); if (ok && s) { s.textContent = "已保存"; setTimeout(() => { if (s.isConnected) s.textContent = ""; }, 1800); } });
}
async function drawerStep(d) {
  if (!S.drawer) return;
  const i = S.nav.indexOf(S.drawer.id);
  if (i < 0) return;
  let id = S.nav[i + d];
  flushNote();
  if (id == null) {                                      // past the end of this page: open the next / previous page
    const np = S.page + d;
    if (np < 1 || np > S.pages) return;
    S.f.page = np > 1 ? String(np) : "";
    await update({ noHash: true, noScroll: true });
    id = d > 0 ? S.nav[0] : S.nav[S.nav.length - 1];
    if (id == null || !S.drawer) return;
  }
  setURL("#job/" + id, false); openDrawer(id);
}

// ═════════════ board ═════════════
let boardSeq = 0;
async function renderBoard() {
  const el = $("#view-board");
  if (!S.statsReady) { el.innerHTML = '<div class="empty">加载中…</div>'; return; }
  const seq = ++boardSeq;
  let r;
  try { r = await B.list("status=all&stage=" + MARKED.join(",") + "&sort=updated&page_size=500"); } catch (e) { if (seq === boardSeq) el.innerHTML = `<div class="empty">加载失败（${esc(e.message)}）</div>`; return; }
  if (seq !== boardSeq || S.tab !== "board") return;
  const cols = {}; MARKED.forEach((s) => (cols[s] = []));
  for (const j of r.items) { const k = prepRow(j); const known = S.byId.get(j.id); const x = known && known._st !== k._st && Date.parse(known.state_at || 0) > Date.parse(k.state_at || 0) ? known : k; S.byId.set(x.id, x); if (cols[x._st]) cols[x._st].push(x); }
  const total = Object.values(cols).reduce((a, c) => a + c.length, 0), hidden = (r.counts.stage || {}).hidden || 0;
  $("#markedCount").textContent = total || "";
  const order = (a, b) => (b.state_at || "").localeCompare(a.state_at || "") || (b.posted_at || "").localeCompare(a.posted_at || "") || b.id - a.id;
  el.innerHTML = `<div class="board-h"><b>${total} 个已标记</b><span>${S.readonly ? "只读备机：可以查看，不能拖动或修改。" : "拖动卡片可以改阶段；点开卡片写备注。"}</span><span class="grow"></span>${hidden ? `<a href="#jobs?stage=hidden&status=all">不感兴趣的 ${hidden} 个 →</a>` : ""}</div>
    <div class="cols">${STAGES.filter(([k]) => k !== "hidden").map(([k, l]) => `<div class="col" data-st="${k}" data-stage="${k}"><h4>${l}<span>${cols[k].length || ""}</span></h4>
      ${cols[k].sort(order).map((j) => `<div class="card" draggable="${S.readonly ? "false" : "true"}" data-id="${j.id}"><div class="ct">${esc(j.title)}</div>
        <div class="cm"><i class="dot" style="--c:${coColor(j.source)}"></i><span>${esc(j._co)}</span>${j.status === "closed" ? '<span class="bad">已下架</span>' : ""}<span class="w">${j._pt != null ? ago(j._pt) : "发现 " + ago(j._ft)}</span></div>
        ${j.note ? `<div class="cnote">${esc(j.note)}</div>` : ""}</div>`).join("") || '<div class="ph">拖到这里</div>'}</div>`).join("")}</div>
    ${total ? "" : '<div class="empty" style="padding-top:28px"><h3>还没有标记的职位</h3><p>在职位列表里点 ☆ 收藏，或在详情里选择阶段。</p></div>'}`;
}

// ═════════════ crawl log ═════════════
const RUN_STATUS = { ok: "正常", partial: "部分完成", running: "进行中", blocked: "被拒绝 / 限流", error: "出错" };
async function renderRuns() {
  const el = $("#view-runs");
  if (!S.ready) { el.innerHTML = '<div class="empty">加载中…</div>'; return; }
  let runs = [];
  try { runs = await B.runs(); } catch (e) { console.error(e); }
  const all = S.sources.filter((x) => x.active), reg = new Map();
  for (const x of all) for (const r of x.regions || []) reg.set(r, (reg.get(r) || 0) + 1);
  if (S.regF && !reg.has(S.regF)) S.regF = "";
  const srcs = all.filter((x) => !S.regF || (x.regions || []).includes(S.regF));
  const regChips = [...reg.entries()].sort((a, b) => b[1] - a[1]);
  const cov = (x) => {
    if (x.site_total == null) return `<span class="cov">${nf(x.open)}</span>`;
    const p = x.site_total ? Math.min(100, Math.round((x.open / x.site_total) * 100)) : 100;
    return `<span class="cov" title="本地在招 ${x.open} / 网站显示 ${x.site_total}"><span class="covbar"><i style="width:${p}%"></i></span>${nf(x.open)} / ${nf(x.site_total)}</span>${x.pending ? `<small>还有 ${x.pending} 个待取详情</small>` : ""}`;
  };
  el.innerHTML = `<h3>各公司来源与覆盖范围<small>${srcs.length} 家</small></h3>
    <div class="exf"><button class="chip${S.regF ? "" : " on"}" data-regf="">全部区域<span class="cc">${all.length}</span></button>
      ${regChips.map(([r, n]) => `<button class="chip${S.regF === r ? " on" : ""}" data-regf="${esc(r)}">${esc(countryName(r))}<span class="cc">${n}</span></button>`).join("")}</div>
    <div class="tw"><table class="srcs srcmain"><thead><tr><th>公司</th><th>抓取区域</th><th>获取方式</th><th>覆盖范围</th><th>每次请求数</th><th>本地在招 / 网站显示</th><th>上次运行</th><th>下次抓取</th></tr></thead><tbody>
    ${srcs.map((x) => `<tr><td><span class="sn"><i class="dot" style="--c:${coColor(x.key)}"></i><a href="#jobs?source=${encodeURIComponent(x.key)}" title="查看这家公司的职位">${esc(x.name)}</a></span></td>
      <td data-l="抓取区域" class="nw">${(x.regions || []).map((r) => `<span class="pill" title="${esc(r)}">${esc(countryName(r))}</span>`).join(" ") || "—"}</td>
      <td data-l="获取方式">${esc(x.method || "")}</td><td data-l="覆盖范围">${esc(x.coverage || "")}</td><td data-l="每次请求数">${esc(x.requests_per_run || "")}</td><td data-l="在招 / 网站">${cov(x)}</td>
      <td data-l="上次运行" class="nw"><span class="st-${x.last_run ? esc(x.last_run.status) : ""}">${x.last_run ? RUN_STATUS[x.last_run.status] || esc(x.last_run.status) : "未运行"}</span>${x.last_run ? " · " + ago(ts(x.last_run.finished_at || x.last_run.started_at)) : ""}${x.last_run && x.last_run.message ? `<small>${esc(x.last_run.message)}</small>` : ""}${x.cooldown_until && ts(x.cooldown_until) > B.now() ? `<small class="st-blocked">暂停到 ${fmtDT(x.cooldown_until)}</small>` : ""}</td>
      <td data-l="下次抓取" class="nw">${x.next_run_at ? fmtDT(x.next_run_at) : "—"}${x.pending ? "<small>积压的详情每 2 小时补一批</small>" : ""}</td></tr>`).join("")}
    </tbody></table></div>
    <h3>最近运行<small>最多 30 条</small></h3><div class="tw"><table><thead><tr><th>开始</th><th>来源</th><th>状态</th><th class="num">列表数</th><th class="num">网站显示</th><th class="num">请求</th><th class="num">抓取</th><th class="num">新增</th><th class="num">更新</th><th class="num">下架</th><th class="num">重新上架</th><th class="num">错误</th><th class="num">耗时</th><th>说明</th></tr></thead><tbody>
    ${runs.map((r) => {
      const sec = r.finished_at ? Math.round((ts(r.finished_at) - ts(r.started_at)) / 1000) : null;
      const dur = sec == null ? "…" : sec < 90 ? sec + " 秒" : Math.round(sec / 60) + " 分";
      return `<tr><td class="nw">${fmtDT(r.started_at)}</td><td class="nw">${esc(srcName(r.source))}</td><td class="nw st-${esc(r.status)}">${RUN_STATUS[r.status] || esc(r.status)}</td><td class="num">${r.listed || "—"}</td><td class="num">${r.scope_total ?? "—"}</td>
        <td class="num">${r.requests}</td><td class="num">${r.fetched}</td><td class="num">${r.new}</td><td class="num">${r.updated}</td><td class="num">${r.closed}</td><td class="num">${r.reopened}</td><td class="num">${r.errors}</td><td class="num">${dur}</td><td>${esc(r.message || "")}</td></tr>`;
    }).join("") || '<tr><td colspan="14">还没有运行记录</td></tr>'}</tbody></table></div>
    <div class="note-box">抓取方式：每家公司每天抓一次，时间按公司错开（见“下次抓取”），不会同时去访问很多网站。抓含新加坡地点的职位，接口一次给出全部国家的公司（Greenhouse、Ashby、Lever 等，见“抓取区域”）也抓美国职位（用于薪资数据，列表默认不显示）；优先用招聘系统公开的接口，一次请求拿到整份列表，
      只对新职位或有变化的职位补取详情，每次最多 40 个；新接入的公司第一次有很多职位要补详情时，每 2 小时补一批，直到补完。单线程、同一网站每个请求间隔 5–8 秒、遵守 robots.txt；
      遇到 429 / 403 / 验证码立即停止该公司并暂停 24 小时。职位连续 2 次不在列表中即标记为下架。查过但没有接入的公司见 <a href="#excluded">未接入</a>。</div>`;
}
// ═════════════ alerts (saved filters → daily e-mail digest) ═════════════
/* An alert is the page's filter query string. The server matches newly found postings against it every morning with
   a port of compute() / Search (jobtracker/alerts.py); the list here shows the server's 7-day count next to this
   page's own count for the same filters, so any difference between the two implementations is visible. */
// schedule strings (server: jobtracker/alerts.py parse_schedule): daily@08:30[,18:00] | every@6h | weekly@1@09:00
const WEEKDAY = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"];
function schedText(sc) {
  const m = /^(daily|every|weekly)@(.+)$/.exec(sc || "daily@08:30");
  if (!m) return sc;
  if (m[1] === "daily") return "每天 " + m[2].split(",").join("、");
  if (m[1] === "every") return `每 ${parseInt(m[2], 10)} 小时`;
  const [d, t] = m[2].split("@"); return `每${WEEKDAY[+d] || ""} ${t}`;
}
function schedToForm(sc) {
  const m = /^(daily|every|weekly)@(.+)$/.exec(sc || "daily@08:30") || [0, "daily", "08:30"];
  $("#schedKind").value = m[1];
  if (m[1] === "daily") $("#schedTimes").value = m[2].split(",").join(", ");
  if (m[1] === "every") $("#schedEvery").value = String(parseInt(m[2], 10));
  if (m[1] === "weekly") { const [d, t] = m[2].split("@"); $("#schedDay").value = d; $("#schedTimes").value = t; }
  schedFormShow();
}
function schedFromForm() {
  const k = $("#schedKind").value, times = $("#schedTimes").value.split(/[,，\s]+/).filter(Boolean)
    .map((t) => { const m = /^(\d{1,2})[:：](\d{2})$/.exec(t); return m && +m[1] < 24 && +m[2] < 60 ? `${m[1].padStart(2, "0")}:${m[2]}` : null; });
  if (k === "every") return "every@" + $("#schedEvery").value + "h";
  if (!times.length || times.includes(null)) return null;
  return k === "weekly" ? `weekly@${$("#schedDay").value}@${times[0]}` : "daily@" + [...new Set(times)].sort().join(",");
}
function schedFormShow() {
  const k = $("#schedKind").value;
  $("#schedDay").hidden = k !== "weekly"; $("#schedEvery").hidden = $("#schedEveryU").hidden = k !== "every"; $("#schedTimes").hidden = k === "every";
  $("#schedTimes").placeholder = k === "daily" ? "08:30, 18:00" : "09:00";
}
let alertEditId = null;
function openAlertDialog(edit) {
  if (S.readonly) { toast(RO_MSG, "", null, 4000); return; }
  alertEditId = edit ? edit.id : null;
  // alerts (jobtracker/alerts.py) do not know resumes: a resume and its fit filter are left out, and the dialog says so
  const noFit = (x) => x.k !== "resume" && x.k !== "fit", inResume = !edit && !!S.f.resume;
  const a = (edit ? activeList(decodeFilters(edit.filters)) : activeList()).filter(noFit);
  if (!edit && !a.length) { toast(inResume ? "提醒不能按简历适配度筛选：先设好公司、级别、技能等条件，再保存为提醒" : "先在筛选栏或搜索框里设好条件，再保存为提醒", "", null, inResume ? 4500 : undefined); return; }
  $("#alertDlgTitle").textContent = edit ? "修改提醒" : "保存为提醒";
  $("#alertName").value = edit ? edit.name : a.slice(0, 3).map((x) => x.label).join(" · ").slice(0, 60);
  schedToForm(edit ? edit.schedule : "daily@08:30");
  $("#alertCond").innerHTML = a.map((x) => `<span class="chip on" title="${esc(x.title || "")}"><b>${esc(x.g)}</b> ${esc(x.label)}</span>`).join("")
    + (edit ? '<small class="al-hint">条件不能在这里改：到“职位”页按新条件重新保存一条，再删掉这条。</small>' : "")
    + (inResume ? '<small class="al-hint">提醒不按简历适配度筛选（新职位要几小时后才匹配完），只按上面这些条件。</small>' : "");
  $("#alertDlg").hidden = false;
  setTimeout(() => $("#alertName").select(), 30);
}
async function saveAlert() {
  const name = $("#alertName").value.trim(), schedule = schedFromForm();
  if (!name) { $("#alertName").focus(); return; }
  if (!schedule) { toast("时间格式是 HH:MM，多个时间用逗号分开，比如 08:30, 18:00"); $("#schedTimes").focus(); return; }
  try {
    if (alertEditId) await B.alertPost(`alerts/${alertEditId}`, { name, schedule });
    else await B.alertPost("alerts", { name, schedule, filters: encodeFilters(Object.assign({}, S.f, { sort: "", group: "", resume: "", fit: [] })) });
    $("#alertDlg").hidden = true; S.alerts = null;
    if (alertEditId) { toast("已修改"); if (S.tab === "alerts") renderAlerts(); }
    else toast(`已保存提醒“${name}”（${schedText(schedule)}）`, "查看", () => { location.hash = "#alerts"; });
  } catch (e) { if (e.readonly) setReadonly(true); toast("保存失败（" + e.message + "）"); }
}
// this page's own count for a filter set: postings first found in the last 7 days that pass it (same rule as the server)
async function localAlertCount(fq) {
  const r = await B.list([fq, "status=open", "first_seen_days=7", "page_size=1"].filter(Boolean).join("&"));   // entered the database in the last 7 days
  return r.total;
}
async function renderAlerts() {
  const el = $("#view-alerts");
  if (!S.ready) { el.innerHTML = '<div class="empty">加载中…</div>'; return; }
  if (!S.alerts) {
    el.innerHTML = '<div class="empty">加载中…</div>';
    try { S.alerts = await B.alerts(); } catch (e) { console.error(e); el.innerHTML = '<div class="empty">加载失败</div>'; return; }
  }
  const A = S.alerts, items = A.items || [], em = A.email || {}, lr = A.last_run;
  const local = {};
  for (const a of items) local[a.id] = await localAlertCount(a.filters);
  const runTxt = lr ? `上次：${fmtDT(lr.started_at)}，${{ ok: `发出 ${lr.jobs} 个职位`, empty: "没有新的匹配，没有发信", error: "发送失败" }[lr.status] || esc(lr.status)}${lr.message ? `（${esc(lr.message)}）` : ""}` : "还没有发过";
  el.innerHTML = `<h3>职位提醒<small>${items.length} 条 · 每条按自己的时间推送（新加坡时间），同一时刻到点的合并成一封邮件</small></h3>
    <div class="al-mail ${em.configured ? "ok" : "warn"}">
      ${em.configured
        ? `<div><b>邮件</b> 发到 ${esc(em.to)}（${esc(em.host)}）<small>${runTxt}${A.next_digest ? " · 下一次 " + fmtDT(A.next_digest) : ""}</small></div><button class="btn" data-al="test"${S.readonly ? " disabled" : ""}>发送测试邮件</button>`
        : `<div><b>邮件还没有配置</b><small>在电脑的终端里运行下面这行，按提示填 Gmail 地址和“应用专用密码”（只保存在云端，权限 600）。配置完会自动发一封测试邮件。</small>
           <code>ssh -t lhsg "cd ~/job-tracker && python3 -m jobtracker.alerts setup-email"</code></div>`}
    </div>
    ${items.length ? `<div class="tw"><table class="srcs al-list"><thead><tr><th>提醒</th><th>条件</th><th>推送时间</th><th>最近 7 天新入库的匹配</th><th>状态</th><th></th></tr></thead><tbody>
    ${items.map((a) => {
      const conds = activeList(decodeFilters(a.filters));
      const diff = a.matches_7d != null && a.matches_7d !== local[a.id];
      return `<tr data-id="${a.id}"><td><span class="sn">${esc(a.name)}</span><small>${a.last_sent_at ? "上次发送 " + ago(ts(a.last_sent_at)) : "还没发过"} · 累计 ${a.sent_total} 个</small></td>
        <td data-l="条件">${conds.map((x) => `<span class="pill" title="${esc(x.title || "")}">${esc(x.g)}：${esc(x.label)}</span>`).join(" ") || "（无条件）"}</td>
        <td data-l="推送时间" class="nw">${esc(schedText(a.schedule))}${a.enabled && a.next_push ? `<small>下次 ${fmtDT(a.next_push)}</small>` : ""}</td>
        <td data-l="7 天匹配" class="nw"><a href="#jobs?${a.filters}${a.filters ? "&" : ""}sort=found">${a.matches_7d ?? "—"} 个</a>${diff ? `<small class="st-partial" title="服务端按同样的规则计算，结果和本页不一致">本页算出 ${local[a.id]} 个</small>` : ""}
          <button class="btn ghost sm" data-al="preview">预览</button></td>
        <td data-l="状态" class="nw">${a.enabled ? '<span class="st-ok">启用</span>' : '<span class="st-partial">已暂停</span>'}</td>
        <td class="nw al-act"><a class="btn ghost sm" href="#jobs?${a.filters}">打开筛选</a><button class="btn ghost sm" data-al="edit"${S.readonly ? " disabled" : ""}>修改</button><button class="btn ghost sm" data-al="toggle"${S.readonly ? " disabled" : ""}>${a.enabled ? "暂停" : "启用"}</button><button class="btn ghost sm" data-al="delete"${S.readonly ? " disabled" : ""}>删除</button></td></tr>
        <tr class="al-prev" data-prev="${a.id}" hidden><td colspan="6"></td></tr>`;
    }).join("")}</tbody></table></div>`
    : `<div class="empty">还没有提醒。在“职位”页设好筛选条件（公司、级别、薪资、关键词……），点工具栏上的 <b>保存为提醒</b>。</div>`}
    <div class="note-box">规则：每次推送的是这条提醒<b>上次推送之后新入库</b>、符合条件的职位（新接入的公司第一次抓到的职位也算）；为了让薪资、级别这类条件准确，还在等 AI 审核的顺延到下一次，最多等 24 小时；
      每个职位每条提醒只发一次；到点时没有匹配就不发信。暂停后重新启用，从启用那一刻开始算。保存时会记下当时的全部筛选条件（包括搜索词），改条件请重新保存一条再删掉旧的；名称和推送时间可以点“修改”。</div>`;
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest && e.target.closest("[data-al]");
  if (!b) return;
  const tr = b.closest("tr[data-id]"), id = tr ? +tr.dataset.id : null, act = b.dataset.al;
  if (act === "edit") { openAlertDialog(S.alerts.items.find((x) => x.id === id)); return; }
  try {
    if (act === "test") { b.disabled = true; await B.alertPost("alerts/test"); toast("测试邮件已发出，请查收"); b.disabled = false; return; }
    if (act === "preview") {
      const row = $(`tr[data-prev="${id}"]`); if (!row) return;
      if (!row.hidden) { row.hidden = true; return; }
      row.firstElementChild.innerHTML = '<small>加载中…</small>'; row.hidden = false;
      const r = await B.alertPreview(id);
      row.firstElementChild.innerHTML = r.items.length ? `<ul class="al-pv">${r.items.map((j) => `<li><a href="#job/${j.id}">${esc(j.title)}</a> <small>${esc(j.company)}${j.salary ? " · " + esc(j.salary) : ""} · ${ago(ts(j.found))}发现</small></li>`).join("")}</ul>` : "<small>最近 7 天没有新发现的匹配</small>";
      return;
    }
    if (act === "toggle") { const a = S.alerts.items.find((x) => x.id === id); await B.alertPost(`alerts/${id}`, { enabled: !a.enabled }); }
    if (act === "delete") { const a = S.alerts.items.find((x) => x.id === id); if (!confirm(`删除提醒“${a.name}”？`)) return; await B.alertPost(`alerts/${id}`, { delete: true }); }
    S.alerts = null; renderAlerts();
  } catch (err) { if (err.readonly) setReadonly(true); toast("操作失败（" + err.message + "）"); if (act === "test") b.disabled = false; }
});
// ═════════════ companies checked but not tracked ═════════════
const EX_ORDER = ["not_allowed", "blocked", "gray", "html", "no_listing", "no_sg", "retest"];
const EX_CLASS = { not_allowed: "off", blocked: "off", gray: "", html: "", no_listing: "", no_sg: "", retest: "" };
async function renderExcluded() {
  const el = $("#view-excluded");
  if (!S.ready) { el.innerHTML = '<div class="empty">加载中…</div>'; return; }
  if (!S.excluded) {
    el.innerHTML = '<div class="empty">加载中…</div>';
    try { S.excluded = await B.excluded(); } catch (e) { console.error(e); el.innerHTML = '<div class="empty">加载失败</div>'; return; }
  }
  const { items = [], statuses = {} } = S.excluded, f = S.exf || "";
  const n = (st) => items.filter((x) => x.status === st).length;
  const rows = items.filter((x) => !f || x.status === f)
    .sort((a, b) => EX_ORDER.indexOf(a.status) - EX_ORDER.indexOf(b.status) || a.company.localeCompare(b.company));
  el.innerHTML = `<h3>查过但没有接入的公司<small>${items.length} 家 · 已接入 ${S.sources.filter((x) => x.active).length} 家见 <a href="#runs">抓取日志</a></small></h3>
    <div class="exf"><button class="chip${f ? "" : " on"}" data-exf="">全部<span class="cc">${items.length}</span></button>
      ${EX_ORDER.filter(n).map((st) => `<button class="chip${f === st ? " on" : ""}" data-exf="${st}">${esc(statuses[st] || st)}<span class="cc">${n(st)}</span></button>`).join("")}</div>
    <div class="tw"><table class="srcs exl"><thead><tr><th>公司</th><th>他们的招聘页</th><th>没有接入的原因</th><th>结论</th><th>检查日期</th></tr></thead><tbody>
    ${rows.map((x) => `<tr><td><span class="sn">${esc(x.company)}</span><small>${esc(x.sector || "")}</small></td>
      <td data-l="招聘页">${esc(x.hosting || "")}</td><td data-l="原因">${esc(x.reason || "")}</td>
      <td data-l="结论" class="nw"><span class="pill ${EX_CLASS[x.status] || ""}">${esc(x.status_label || statuses[x.status] || x.status)}</span></td>
      <td data-l="检查日期" class="nw">${esc(x.checked || "")}</td></tr>`).join("") || '<tr><td colspan="5">没有</td></tr>'}
    </tbody></table></div>
    <div class="note-box">每家都按同样的规则检查过：只从云端发请求、先看 robots.txt、如实标明身份、低频；被 robots.txt 或使用条款禁止、需要登录 / 会话 / 签名、或者遇到验证页的，一律不接入。
      “灰色地带”指技术上能访问、但明显违背网站本意（比如 robots.txt 禁止了招聘页本身）。“只能解析网页”的以后可以再考虑。这些公司可以用官方的职位提醒邮件代替。</div>`;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest("[data-regf]");
  if (!b) return;
  S.regF = b.dataset.regf; renderRuns();
});
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest("[data-exf]");
  if (!b) return;
  S.exf = b.dataset.exf; renderExcluded();
});
function renderCrawl() {
  const el = $("#crawl"); if (!S.stats) return;
  const act = S.sources.filter((x) => x.active);
  const last = act.map((x) => x.last_run && (x.last_run.finished_at || x.last_run.started_at)).filter(Boolean).sort().pop();
  const running = act.some((x) => x.last_run && x.last_run.status === "running");
  const bad = act.filter((x) => (x.last_run && ["blocked", "error"].includes(x.last_run.status)) || (x.cooldown_until && ts(x.cooldown_until) > B.now()));
  el.className = "crawl" + (bad.length ? " bad" : running ? " run" : "");
  el.innerHTML = `<i></i><span>${running ? "抓取中 · " : ""}${last ? ago(ts(last)) + "更新" : "尚未抓取"} · ${act.length} 家${bad.length ? ` · ${bad.length} 家异常` : ""}</span>`;
  el.title = bad.length ? "异常：" + bad.map((x) => x.name).join("、") : "查看抓取日志";
  renderRole();
}

// ═════════════ read-only standby ═════════════
/* api/stats says which copy this is. On the standby (role "standby") the data is a replica that is synced every few
   minutes and every write is refused, so the page says so and switches the write controls off. */
function setReadonly(on) {
  if (S.readonly === !!on) return;
  S.readonly = !!on;
  renderRole();
  if (!S.ready) return;
  if (S.tab === "jobs") renderList(S.shown); else if (S.tab === "board") renderBoard();
  if (S.drawer) { const id = S.drawer.id; openDrawer(id); }
}
function renderRole() {
  const bar = $("#rolebar"), pill = $("#roPill"), st = S.stats || {};
  document.documentElement.classList.toggle("ro", S.readonly);
  bar.hidden = pill.hidden = !S.readonly;
  if (!S.readonly) return;
  const t = ts(st.synced_at), stale = t != null && B.now() - t > 2 * 3600e3;
  const when = t != null ? `${fmtDT(st.synced_at)}（${ago(t)}同步）` : st.synced_at ? esc(st.synced_at) : "时间未知";
  bar.className = "rolebar" + (stale ? " stale" : "");
  bar.innerHTML = `${I.lock}<b>只读备机</b><span>数据截至 ${when}${stale ? "，超过 2 小时没有同步，可能已经过期" : ""}。这里可以浏览和搜索，不能收藏、改阶段或写备注${/^https?:[/][/]/.test(st.primary_url || "") ? `；要改请到<a href="${esc(st.primary_url)}">主机</a>` : ""}。</span>`;
  pill.className = "ro-pill" + (stale ? " stale" : "");
  pill.title = `只读备机 · 数据截至 ${t != null ? fmtDT(st.synced_at) : st.synced_at || "未知"}`;
}

// ═════════════ AI review progress ═════════════
const RV_STATE = { running: ["run", "运行中"], waiting: ["wait", "等待中"], done: ["done", "已完成"], starting: ["run", "启动中"] };
const mins = (m) => (m == null ? "—" : m < 1 ? "不到 1 分钟" : m < 60 ? `${Math.round(m)} 分钟` : `${Math.floor(m / 60)} 小时${Math.round(m % 60) ? ` ${Math.round(m % 60)} 分` : ""}`);
const pctText = (x) => (typeof x === "number" ? `${Math.round(x * 1000) / 10}%` : "—");
let reviewSeq = 0;
async function loadReview(manual) {
  const seq = ++reviewSeq;
  try {
    const r = await B.reviewProgress();
    if (seq !== reviewSeq) return;
    S.review = { ...r, loaded_at: Date.now(), error: null };
  } catch (e) {
    if (seq !== reviewSeq) return;
    S.review = { ...(S.review || {}), error: e.message, loaded_at: Date.now() };
    if (manual) toast("读取审核进度失败（" + e.message + "）", "", null, 3000);
  }
  renderReviewDot();
  if (S.tab === "review") renderReview();
}
const reviewActive = () => { const d = S.review && S.review.available && S.review.data; return !!d && (d.state === "running" || d.state === "waiting" || d.state === "starting"); };
function renderReviewDot() { const dot = $("#reviewDot"); dot.hidden = !reviewActive(); dot.className = "tdot" + (S.review && S.review.data && S.review.data.state === "waiting" ? " wait" : ""); }
const RV_FIELD = { title: "标题", locations: "地点", workplace_type: "办公方式", employment_type: "雇佣类型", level: "职级", min_years: "最低年限", degree: "学历", posted_date: "发布日期" };
const rvEngName = (k) => k === "not reviewed" ? "未审核" : k === "given up" ? "放弃（3 次未通过）" : k === "local:jr-v2c-q8" ? "本地模型 Q8（Ollama）" : k === "local:jr-v2c" ? "本地模型（4 位，旧服务）"
  : k.startsWith("agy:") ? "Gemini · " + k.slice(4) : k.startsWith("claude:") ? "Claude · " + k.slice(7) : k.startsWith("local:") ? "本地模型 · " + k.slice(6) : k || "未知";
const rvPct = (n, d) => (d ? `${Math.round((1000 * n) / d) / 10}%` : "—");
function rvLocalCard(d) {
  const L = d.local || {}, g = L.gpu, rr = d.recent_rate;
  if (!g && !("ollama" in L) && !rr) return "";
  const vram = g ? g.vram_used_mb / g.vram_total_mb : null;
  const hm = (x) => x.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
  const models = L.ollama == null ? '<p class="rv-none">Ollama 没有响应（WSL 未启动或服务停止）</p>'
    : L.ollama.length ? `<ul class="rv-cool">${L.ollama.map((m) => { const ex = m.expires_at ? new Date(m.expires_at) : null; return `<li><b>${esc(m.name)}</b><span>${nf(m.vram_mb)} MB${ex && !isNaN(ex) ? ` · ${hm(ex)} 自动卸载` : ""}</span></li>`; }).join("")}</ul>`
    : '<p class="rv-none">没有加载模型（显存已释放）</p>';
  return `<div class="rv-card"><h4>本地模型 · GPU</h4>
    ${g ? `<div class="rv-m"><div class="rv-ml"><span>显存</span><b>${nf(g.vram_used_mb)} / ${nf(g.vram_total_mb)} MB</b></div><div class="rv-bar s${vram >= 0.9 ? " hot" : ""}"><i style="width:${Math.min(100, vram * 100)}%"></i></div><small>GPU 占用 ${g.util_pct}%（最近一批时采样）</small></div>` : ""}
    <div class="rv-m">${models}</div>
    ${rr ? `<div class="rv-m"><div class="rv-ml"><span>最近 ${nf(rr.postings)} 条</span><b>${rr.sec_per_posting} 秒/条</b></div><small>约每分钟 ${Math.round(600 / rr.sec_per_posting) / 10} 条</small></div>` : ""}</div>`;
}
function rvQuality(q) {
  if (!q) return "";
  const be = Object.entries(q.by_engine || {}).sort((a, b) => b[1] - a[1]), tot = be.reduce((a, [, n]) => a + n, 0);
  const src = `<h3>审核来源<small>在招职位当前生效的审核来自哪个模型</small></h3>
    <div class="tw"><table class="rv-t"><thead><tr><th>来源</th><th class="num">职位</th><th class="num">占比</th><th class="rv-sharec"></th></tr></thead><tbody>
    ${be.map(([k, n]) => `<tr><td class="nw">${esc(rvEngName(k))}</td><td class="num">${nf(n)}</td><td class="num">${rvPct(n, tot)}</td><td class="rv-sharec"><div class="rv-bar s"><i style="width:${tot ? (100 * n) / tot : 0}%"></i></div></td></tr>`).join("")}</tbody></table></div>`;
  const F = q.local_fields || {}, nloc = q.local_reviewed || 0;
  const fields = nloc ? `<h3>本地模型对各字段的处理<small>${nf(nloc)} 个由本地模型审核的在招职位</small></h3>
    <div class="tw"><table class="rv-t"><thead><tr><th>字段</th><th class="num">保持原值</th><th class="num">改正</th><th class="num">补充</th><th class="num">原文未提及</th><th class="num">引用核对通过</th></tr></thead><tbody>
    ${Object.keys(RV_FIELD).filter((f) => F[f]).map((f) => { const x = F[f], n = x.ok + x.corrected + x.filled + x.unknown, ev = x.verified + x.unverified;
      return `<tr><td class="nw">${RV_FIELD[f]}</td><td class="num">${rvPct(x.ok, n)}</td><td class="num">${rvPct(x.corrected, n)}</td><td class="num">${rvPct(x.filled, n)}</td><td class="num">${rvPct(x.unknown, n)}</td><td class="num">${ev ? rvPct(x.verified, ev) : "—"}</td></tr>`; }).join("")}</tbody></table></div>
    <p class="rv-foot" style="margin-top:6px">“改正”和“补充”必须附上 JD 原文引用；引用核对通过 = 引用确实出现在原文里，没通过的值不会被采用。</p>` : "";
  const hours = [], now = new Date(); now.setMinutes(0, 0, 0);
  for (let i = 23; i >= 0; i--) hours.push(new Date(now.getTime() - i * 3600000));
  const per = {}; for (const h of q.hourly || []) { const k = new Date(h.hour).getTime(); (per[k] = per[k] || {})[h.model] = (per[k][h.model] || 0) + h.n; }
  const totals = hours.map((h) => Object.values(per[h.getTime()] || {}).reduce((a, b) => a + b, 0)), mx = Math.max(1, ...totals);
  const chart = (q.hourly || []).length ? `<h3>近 24 小时审核量<small>每小时存入的审核结果，悬停看各模型明细</small></h3>
    <div class="rv-card"><div class="rv-hours">${hours.map((h, i) => { const m = per[h.getTime()] || {}, tip = `${h.getHours()}:00 · ${totals[i]} 条` + Object.entries(m).map(([k, n]) => `\n${rvEngName(k)} ${n}`).join("");
      return `<div class="rv-hb" title="${esc(tip)}"><i style="height:${(100 * totals[i]) / mx}%"></i><span>${i % 3 === 0 ? h.getHours() : ""}</span></div>`; }).join("")}</div></div>` : "";
  return src + fields + chart;
}
function renderReview() {
  const el = $("#view-review"), r = S.review;
  if (!r) { el.innerHTML = '<div class="empty">正在读取审核进度…</div>'; return; }
  if (!r.available) {
    el.innerHTML = `<div class="empty">${I.empty}<h3>${r.error ? "读取审核进度失败" : "还没有审核进度"}</h3><p>${r.error ? esc(r.error) : "AI 审核运行之后，这里会显示已审数量、预计完成时间和各引擎的用量。"}</p><button class="btn" data-rv="refresh">${I.refresh} 重新读取</button></div>`;
    return;
  }
  const d = r.data || {}, pub = ts(r.published_at), age = pub != null ? (Date.now() - pub) / 60000 : null;
  const [cls, name] = RV_STATE[d.state] || (String(d.state || "").startsWith("stopped") ? ["stop", "已停止"] : ["stop", esc(d.state || "未知")]);
  const stalled = (cls === "run" || cls === "wait") && age != null && age > 15;
  const open = d.open || 0, ver = d.verified || 0, inv = d.invalid || 0, pct = open ? (100 * ver) / open : 0;
  const eta = cls === "run" && d.eta_min != null && pub != null ? new Date(pub + d.eta_min * 60000) : null;
  const etaClock = eta ? (eta.toDateString() === new Date().toDateString() ? "" : `${eta.getMonth() + 1}/${eta.getDate()} `) + eta.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" }) : "";
  const c = d.claude || {}, reset = c.resets_at ? new Date(c.resets_at * 1000) : null;
  const meter = (label, x, extra) => `<div class="rv-m"><div class="rv-ml"><span>${label}</span><b>${pctText(x)}</b></div><div class="rv-bar s${typeof x === "number" && x >= 0.9 ? " hot" : ""}"><i style="width:${typeof x === "number" ? Math.min(100, x * 100) : 0}%"></i></div>${extra ? `<small>${extra}</small>` : ""}</div>`;
  const cool = Object.entries(d.cooldowns || {}), eng = Object.entries(d.engines || {});
  const tot = eng.reduce((a, [, s]) => ({ calls: a.calls + (s.calls || 0), ok: a.ok + (s.ok || 0), jobs: a.jobs + (s.jobs || 0), in: a.in + (s.in || 0), out: a.out + (s.out || 0), cost: a.cost + (s.cost || 0), sec: a.sec + (s.sec || 0), failed: a.failed + (s.failed || 0) }),
    { calls: 0, ok: 0, jobs: 0, in: 0, out: 0, cost: 0, sec: 0, failed: 0 });
  const erow = (k, s, total) => `<tr${total ? ' class="tot"' : ""}><td class="nw">${esc(k)}</td><td class="num">${total ? "" : (d.batch_sizes || {})[k] ?? "—"}</td><td class="num">${nf(s.ok)} / ${nf(s.calls)}</td><td class="num">${nf(s.jobs)}</td>
    <td class="num">${s.failed != null ? nf(s.failed) : "—"}</td><td class="num">${s.jobs ? Math.round((100 * (s.sec || 0)) / s.jobs) / 100 : "—"}</td>
    <td class="num">${nf(s.in)}</td><td class="num">${nf(s.out)}</td><td class="num">${s.cost ? "$" + (Math.round(s.cost * 1000) / 1000) : "—"}</td><td class="num">${mins((s.sec || 0) / 60)}</td></tr>`;
  el.innerHTML = `<div class="rv">
    <div class="rv-head"><span class="rv-state ${cls}${stalled ? " stalled" : ""}"><i></i>${name}</span><span class="rv-cur">${esc(d.current || "")}</span><span class="grow"></span>
      <span class="rv-upd">${pub != null ? ago(pub, Date.now()) + "更新" : ""}${reviewActive() ? " · 每 30 秒自动刷新" : ""}</span><button class="ib" data-rv="refresh" title="立即刷新">${I.refresh}</button></div>
    ${stalled ? `<div class="callout warn">状态显示还在运行，但已经 ${mins(age)}没有新的进度，可能已经中断。</div>` : ""}
    ${r.error ? `<div class="callout warn">刚才一次刷新失败（${esc(r.error)}），下面是上一次读到的进度。</div>` : ""}
    <div class="rv-card rv-main"><div class="rv-big"><b>${nf(ver)}</b><span>/ ${nf(open)} 个在招职位已审核</span><em>${Math.round(pct * 10) / 10}%</em></div>
      <div class="rv-bar"><i style="width:${Math.min(100, pct)}%"></i></div>
      <div class="rv-nums"><div><b>${nf(d.remaining ?? Math.max(open - ver - inv, 0))}</b><span>剩余</span></div><div><b>${nf(inv)}</b><span>放弃（3 次未通过）</span></div><div><b>${nf(d.done_this_run || 0)}</b><span>本次已审</span></div>
        <div><b>${mins(d.elapsed_min)}</b><span>本次已运行</span></div><div><b>${eta ? mins(d.eta_min) : cls === "done" ? "已完成" : "—"}</b><span>${eta ? `预计还需 · 约 ${etaClock} 完成` : "预计还需"}</span></div></div></div>
    <div class="rv-grid">
      ${c.five_hour != null || c.seven_day != null ? `<div class="rv-card"><h4>Claude 订阅额度</h4>${meter("5 小时窗口", c.five_hour, reset ? `${reset.toLocaleString("zh-CN", { hour12: false, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })} 重置` : "")}${meter("7 天", c.seven_day, "")}</div>` : ""}
      <div class="rv-card"><h4>冷却中的引擎</h4>${cool.length ? `<ul class="rv-cool">${cool.map(([k, v]) => `<li><b>${esc(k)}</b><span>到 ${esc(v)}</span></li>`).join("")}</ul>` : '<p class="rv-none">没有</p>'}
        ${d.last_error ? `<h4 style="margin-top:12px">最近一次错误</h4><p class="rv-err">${esc(d.last_error)}</p>` : ""}</div>
      ${rvLocalCard(d)}
    </div>
    <h3>各引擎用量<small>本次运行</small></h3>
    <div class="tw"><table class="rv-t"><thead><tr><th>引擎</th><th class="num">每批</th><th class="num">调用 成功 / 总数</th><th class="num">职位</th><th class="num">跳过</th><th class="num">秒/条</th><th class="num">输入 token</th><th class="num">输出 token</th><th class="num">Claude 标价</th><th class="num">用时</th></tr></thead>
      <tbody>${eng.map(([k, s]) => erow(k, s)).join("") || '<tr><td colspan="10">还没有调用记录</td></tr>'}${eng.length > 1 ? erow("合计", tot, true) : ""}</tbody></table></div>
    ${rvQuality(r.quality)}${r.quality_error ? `<p class="rv-err">${esc(r.quality_error)}</p>` : ""}
    <p class="rv-foot"><a href="#jobs?review=verified">查看已审核的职位</a> · <a href="#jobs?review=none">还没审核的</a>
      ${d.run != null ? ` · 第 ${esc(d.run)} 次运行` : ""}${d.updated ? ` · 运行端时间 ${esc(String(d.updated).replace("T", " "))}` : ""}</p>
    ${r.md ? `<details class="rv-md"><summary>原始进度文本</summary><pre>${esc(r.md)}</pre></details>` : ""}</div>`;
}

// ═════════════ theme ═════════════
function applyTheme() {
  const t = P.theme === "light" || P.theme === "dark" ? P.theme : "auto";
  if (t === "auto") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
  const b = $("#themeBtn"); b.innerHTML = I[t === "auto" ? "auto" : t === "light" ? "sun" : "moon"];
  b.title = "主题：" + (t === "auto" ? "跟随系统" : t === "light" ? "浅色" : "深色") + "（点击切换）";
}

// ═════════════ routing ═════════════
let curHash = null;
const listHash = () => { const q = encodeFilters(S.f); return "#jobs" + (q ? "?" + q : ""); };
function setURL(h, push) {          // returns true when a new history entry was added
  curHash = h;
  if (location.hash === h || (h === "#jobs" && !location.hash)) return false;
  try { history[push ? "pushState" : "replaceState"](push ? { jt: 1 } : history.state, "", h); return !!push; } catch (e) { return false; }
}
function syncHash() { if (S.tab === "jobs" && !S.drawer) setURL(listHash(), false); }
const TABS = ["jobs", "resumes", "board", "runs", "review", "excluded", "alerts"];
function showTab() {
  $$("#tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === S.tab));
  const onTab = $("#tabs a.on"); if (onTab && onTab.scrollIntoView) onTab.scrollIntoView({ block: "nearest", inline: "nearest" });   // phones: the tab strip scrolls
  for (const t of TABS) $("#view-" + t).hidden = t !== S.tab;
  closeSheet(); hidePeek();
  if (S.tab === "jobs") return update({ noHash: true, noScroll: true });
  if (S.tab === "board") renderBoard(); else if (S.tab === "runs") renderRuns();
  else if (S.tab === "excluded") renderExcluded(); else if (S.tab === "alerts") renderAlerts();
  else if (S.tab === "resumes") { if (window.JT_RESUME) JT_RESUME.render(); } else { renderReview(); loadReview(); }
}
function route(h, initial) {
  curHash = h;
  const m = /^#job\/(\d+)$/.exec(h);
  if (m) { if (initial) showTab(); if (S.ready) openDrawer(+m[1]); else S.pendingJob = +m[1]; return; }
  closeDrawerUI(); S.pushed = false;
  const body = h.replace(/^#/, ""), qi = body.indexOf("?"), tab = qi < 0 ? body : body.slice(0, qi), prevTab = S.tab;
  let dirty = !!initial;
  S.tab = TABS.includes(tab) ? tab : "jobs";
  if (qi >= 0 || initial) {                       // a bare "#jobs" keeps the filters you had
    const f = decodeFilters(qi < 0 ? "" : body.slice(qi + 1));
    if (initial || encodeFilters(f) !== encodeFilters(S.f)) {
      S.f = f; dirty = true;
      $("#q").value = S.f.q; $("#searchBox").classList.toggle("has", !!S.f.q);
    }
  }
  if (dirty || S.tab !== prevTab) showTab();       // closing the drawer changes nothing here, so the list keeps its scroll position
  syncHash();                                      // "#jobs" alone becomes the full address of the current filters again
}
function go(h) { if (h === curHash) return; S.pushed = setURL(h, true) && /^#job\//.test(h); route(h); }
function closeDrawer() {
  if (!S.drawer) return;
  const pushed = S.pushed; S.pushed = false;
  closeDrawerUI();
  if (pushed) { curHash = null; history.back(); } else { setURL(S.tab === "jobs" ? listHash() : "#" + S.tab, false); }
}
function onLocation() { const h = location.hash || "#jobs"; if (h !== curHash) route(h); }

// ═════════════ search box ═════════════
function setQuery(q) {
  S.f.q = q; S.f.page = "";
  $("#searchBox").classList.toggle("has", !!q);
  if ($("#q").value !== q) $("#q").value = q;
  if (S.tab !== "jobs") { S.tab = "jobs"; showTab(); syncHash(); } else update({ debounce: 140 });
}

// ═════════════ list cursor (keyboard) ═════════════
let quietScroll = 0;                 // scrolling caused by the keyboard cursor must not dismiss the peek it is about to show
function setCur(id, scroll = true) {
  S.cur = id;
  for (const r of $$("#list .row.cur")) r.classList.remove("cur");
  const row = id != null && $(`#list .row[data-id="${id}"]`);
  if (!row) return;
  row.classList.add("cur");
  if (!scroll) return;
  hidePeek(); quietScroll = performance.now() + 250;
  row.scrollIntoView({ block: "nearest" });
  if (!P.sum && !isMobile() && !S.drawer) peekT = setTimeout(() => showPeek(row, id), 320);
}
function moveCur(d) {
  if (S.tab !== "jobs" || !S.nav.length) return;
  let i = S.nav.indexOf(S.cur);
  i = i < 0 ? (d > 0 ? 0 : S.nav.length - 1) : Math.max(0, Math.min(S.nav.length - 1, i + d));
  const id = S.nav[i];
  while (!$(`#list .row[data-id="${id}"]`) && renderMore()) { /* render until the row exists */ }
  setCur(id);
}

// ═════════════ mobile filter sheet ═════════════
function openSheet() { $("#side").classList.add("open"); $("#smask").hidden = false; }
function closeSheet() { $("#side").classList.remove("open"); $("#smask").hidden = true; }

// ═════════════ events ═════════════
function changed() { S.f.page = ""; update(); }       // a new filter starts again at page 1
function bind() {
  const side = $("#side"), list = $("#list"), q = $("#q");
  side.addEventListener("click", (e) => {
    const t = e.target;
    if (t.closest("[data-side-close]")) return closeSheet();
    const tile = t.closest("[data-tile]");
    if (tile) {
      const over = TILES[+tile.dataset.tile][2];
      if (!over) { closeSheet(); return go("#board"); }
      S.f = { ...freshFilters(), ...over, group: S.f.group, resume: S.f.resume }; q.value = ""; $("#searchBox").classList.remove("has");
      return changed();
    }
    const ft = t.closest(".ft");
    if (ft) { const sec = ft.closest(".fg"), open = !sec.classList.contains("open"); sec.classList.toggle("open", open); ft.setAttribute("aria-expanded", open); P.open[sec.dataset.g] = open; return savePrefs(); }
    const fa = t.closest("[data-fa]");
    if (fa) {
      const [act, g] = fa.dataset.fa.split(":");
      if (act === "reset") { S.f = { ...freshFilters(), group: S.f.group, resume: S.f.resume }; q.value = ""; $("#searchBox").classList.remove("has"); S.ui.orgQ = ""; const mi = $(".mini", side); if (mi) mi.value = ""; }
      else if (act === "invert") { if (!S.f[g].length) return toast("先勾选要排除的公司，再点“反选”", "", null, 3000); S.f[g] = S.all.sources.filter((k) => !S.f[g].includes(k)); }
      else if (act === "tech") S.f.family = TECH_FAMILIES.slice();
      else if (act === "marked") S.f.stage = MARKED.slice();
      else if (act === "allstages") S.f.stage = STAGE_KEYS.slice();
      else if (act === "more") { if (g === "org") S.ui.orgAll = !S.ui.orgAll; else S.ui.tagAll = !S.ui.tagAll; return renderSide(); }
      else if (act === "clear") {
        if (g === "time") { S.f.posted_days = ""; S.f.found_days = ""; } else if (g === "loc") { S.f.country = []; S.f.workplace = []; } else if (g === "status") S.f.status = "open"; else S.f[g] = [];
      }
      return changed();
    }
    const b = t.closest("button[data-k]");
    if (b) {
      const k = b.dataset.k, v = b.dataset.v;
      if (ARR.includes(k)) S.f[k] = S.f[k].includes(v) ? S.f[k].filter((x) => x !== v) : S.f[k].concat(v);
      else if (k === "status" || k === "tag_mode") S.f[k] = v;
      else S.f[k] = S.f[k] === v ? DEF[k] : v;
      changed();
    }
  });
  side.addEventListener("change", (e) => {
    const c = e.target;
    if (c.matches && c.matches("input[type=checkbox][data-k]")) { const k = c.dataset.k, v = c.dataset.v; S.f[k] = c.checked ? S.f[k].concat(v) : S.f[k].filter((x) => x !== v); changed(); }
  });
  side.addEventListener("input", (e) => { if (e.target.classList.contains("mini")) { S.ui.orgQ = e.target.value; renderSide(); } });
  $("#smask").addEventListener("click", closeSheet);

  // toolbar
  $("#sideBtn").addEventListener("click", () => { if (isMobile()) openSheet(); else { P.side = !P.side; savePrefs(); renderBar(); } });
  $("#groupBtn").addEventListener("click", () => { S.f.group = S.f.group ? "" : "company"; changed(); });
  $("#sumBtn").addEventListener("click", () => { P.sum = !P.sum; savePrefs(); renderBar(); renderList(S.shown); });
  $("#sort").addEventListener("change", (e) => { const v = e.target.value; S.f.sort = v === defSort() ? "" : v; changed(); });
  $("#exportBtn").addEventListener("click", exportCSV);
  $("#alertBtn").addEventListener("click", () => openAlertDialog());
  $("#alertSave").addEventListener("click", saveAlert);
  $("#alertName").addEventListener("keydown", (e) => { if (e.key === "Enter") saveAlert(); });
  $("#schedKind").addEventListener("change", schedFormShow);
  $("#alertDlg").addEventListener("click", (e) => { if (e.target.id === "alertDlg" || e.target.closest("[data-close]")) $("#alertDlg").hidden = true; });
  $("#chips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-rm]"); if (!b) return;
    if (b.dataset.rm === "all") { S.f = { ...freshFilters(), group: S.f.group, resume: S.f.resume, sort: S.f.sort === "relevance" ? "" : S.f.sort }; q.value = ""; $("#searchBox").classList.remove("has"); }
    else { const a = activeList()[+b.dataset.rm]; if (a) removeFilter(a.k, a.v); $("#searchBox").classList.toggle("has", !!S.f.q); }
    changed();
  });
  if (window.ResizeObserver) new ResizeObserver(() => document.documentElement.style.setProperty("--bar-h", $("#bar").offsetHeight + "px")).observe($("#bar"));
  // On a phone the header scrolls away except for its last row (the search box). How tall the part above it is depends on
  // how the tabs wrap, so it is measured instead of assumed.
  const fitTop = () => document.documentElement.style.setProperty("--row1", Math.max(0, $("#top").offsetHeight - $("#searchBox").offsetHeight - 1) + "px");
  if (window.ResizeObserver) new ResizeObserver(fitTop).observe($("#top"));
  fitTop();

  // search box
  let composing = false;
  q.addEventListener("compositionstart", () => { composing = true; });
  q.addEventListener("compositionend", () => { composing = false; setQuery(q.value); });
  q.addEventListener("input", () => { if (!composing) setQuery(q.value); });
  q.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "Enter") { e.preventDefault(); q.blur(); S.cur = null; moveCur(1); }
  });
  $("#qClear").addEventListener("click", () => { setQuery(""); q.focus(); });

  // list
  list.addEventListener("click", (e) => {
    const t = e.target;
    const em = t.closest("[data-empty]");
    if (em) { if (em.dataset.empty === "q") setQuery(""); else { S.f = { ...freshFilters(), group: S.f.group }; q.value = ""; $("#searchBox").classList.remove("has"); changed(); } return; }
    const only = t.closest("[data-only]");
    if (only) { S.f.source = [only.dataset.only]; S.f.group = ""; return changed(); }
    const gh = !only && t.closest(".gh");
    if (gh) { const k = gh.dataset.g; if (S.ui.gclosed.has(k)) S.ui.gclosed.delete(k); else S.ui.gclosed.add(k); buildView(); return renderList(S.shown); }
    const row = t.closest(".row"); if (!row) return;
    const id = +row.dataset.id, act = t.closest("[data-act]");
    if (act) { e.preventDefault(); return act.dataset.act === "star" ? toggleStar(id) : toggleHide(id); }
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;          // let the title link open a new tab
    if (window.getSelection && String(window.getSelection())) return;      // selecting text is not a click
    e.preventDefault(); go("#job/" + id);
  });
  $("#foot").addEventListener("click", (e) => {
    if (e.target.closest("#moreBtn")) return renderMore();
    const pg = e.target.closest("[data-pg]"); if (pg && !pg.disabled) goPage(+pg.dataset.pg);
  });
  $("#foot").addEventListener("change", (e) => {
    if (e.target.id !== "pageSize") return;
    const first = (S.page - 1) * pageSize();                 // stay at the same postings: the page that holds the first one shown
    P.ps = +e.target.value; savePrefs();
    const np = Math.floor(first / pageSize()) + 1;
    S.f.page = np > 1 ? String(np) : "";
    update({ toList: true });
  });
  if (window.IntersectionObserver) new IntersectionObserver((en) => { if (en.some((x) => x.isIntersecting)) fillList(); }, { rootMargin: "900px 0px" }).observe($("#foot"));
  window.addEventListener("resize", fillList);
  if (matchMedia("(hover: hover)").matches) {
    list.addEventListener("mousemove", (e) => {
      if (P.sum) return;
      const t = e.target.closest(".t"), row = t && t.closest(".row");
      if (!row) return hidePeek();
      const id = +row.dataset.id; if (id === peekId) return;
      hidePeek();
      peekT = setTimeout(() => showPeek(row, id), performance.now() - peekWarm < 500 ? 90 : 420);
    });
    list.addEventListener("mouseleave", hidePeek);
    list.addEventListener("mousedown", hidePeek);
  }
  window.addEventListener("scroll", () => { if (performance.now() > quietScroll) hidePeek(); }, { passive: true });

  // drawer
  $("#mask").addEventListener("click", closeDrawer);
  $("#drawer").addEventListener("click", (e) => {
    const d = e.target.closest("[data-d]");
    if (d) {
      const a = d.dataset.d;
      if (a === "close") closeDrawer(); else if (a === "prev") drawerStep(-1); else if (a === "next") drawerStep(1);
      else if (a === "copy") copyText(location.href.split("#")[0] + "#job/" + S.drawer.id).then(() => toast("已复制链接", "", null, 2000));
      return;
    }
    const st = e.target.closest("[data-stage]");
    if (st && S.drawer) { const id = S.drawer.id, j = S.byId.get(id); if (!j) return; const k = st.dataset.stage; saveState(id, { stage: j.stage === k ? null : k }).then(refreshDrawerEvents); }
  });
  $("#drawer").addEventListener("focusout", (e) => { if (e.target.id === "note") flushNote(); });
  $("#drawer").addEventListener("keydown", (e) => { if (e.target.id === "note" && e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); e.target.blur(); } });

  // board (drag and drop)
  const board = $("#view-board");
  board.addEventListener("click", (e) => { const c = e.target.closest(".card"); if (c) go("#job/" + c.dataset.id); });
  board.addEventListener("dragstart", (e) => { const c = e.target.closest(".card"); if (!c) return; e.dataTransfer.setData("text/plain", c.dataset.id); e.dataTransfer.effectAllowed = "move"; c.classList.add("drag"); });
  board.addEventListener("dragend", () => { $$(".drag, .drop", board).forEach((x) => x.classList.remove("drag", "drop")); });
  board.addEventListener("dragover", (e) => { const col = e.target.closest(".col"); if (!col) return; e.preventDefault(); $$(".col.drop", board).forEach((x) => x !== col && x.classList.remove("drop")); col.classList.add("drop"); });
  board.addEventListener("drop", (e) => {
    const col = e.target.closest(".col"); if (!col) return; e.preventDefault();
    const id = +e.dataTransfer.getData("text/plain"), j = S.byId.get(id);
    if (j && j._st !== col.dataset.stage) saveState(id, { stage: col.dataset.stage }); else renderBoard();
  });

  // in-app links
  document.addEventListener("click", (e) => {
    const a = e.target.closest('a[href^="#"]');
    if (!a || e.defaultPrevented || e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
    e.preventDefault(); go(a.getAttribute("href"));
  });
  window.addEventListener("popstate", onLocation);
  window.addEventListener("hashchange", onLocation);

  // AI review progress
  $("#view-review").addEventListener("click", (e) => {
    const b = e.target.closest("[data-rv]"); if (!b) return;
    if (b.dataset.rv === "refresh") loadReview(true);
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && S.tab === "review") loadReview(); });

  $("#themeBtn").addEventListener("click", () => { P.theme = P.theme === "auto" ? "light" : P.theme === "light" ? "dark" : "auto"; savePrefs(); applyTheme(); });
  $("#helpBtn").addEventListener("click", () => { $("#help").hidden = false; });
  $("#help").addEventListener("click", (e) => { if (e.target.id === "help" || e.target.closest("[data-close]")) $("#help").hidden = true; });

  document.addEventListener("keydown", (e) => {
    const el = e.target, typing = el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable;
    if (e.key === "Escape") {
      if (!$("#help").hidden) $("#help").hidden = true;
      else if (S.drawer) { if (el.id === "note") el.blur(); else closeDrawer(); }
      else if ($("#side").classList.contains("open")) closeSheet();
      else if (S.f.q) { setQuery(""); if (el !== q) q.blur(); }
      else if (el === q) q.blur();
      return;
    }
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key;
    if (k === "/") { e.preventDefault(); if (S.drawer) closeDrawer(); q.focus(); q.select(); return; }
    if (k === "?") { $("#help").hidden = false; return; }
    if (S.tab !== "jobs" && !S.drawer) return;
    if (k === "j" || k === "ArrowDown") { e.preventDefault(); S.drawer ? drawerStep(1) : moveCur(1); }
    else if (k === "k" || k === "ArrowUp") { e.preventDefault(); S.drawer ? drawerStep(-1) : moveCur(-1); }
    else {
      const id = S.drawer ? S.drawer.id : S.cur; if (id == null) return;
      if (k === "Enter" && !S.drawer) { if (el.closest && el.closest("button, a")) return; e.preventDefault(); go("#job/" + id); }
      else if (k === "s") toggleStar(id);
      else if (k === "x") { const i = S.nav.indexOf(id), next = S.nav[i + 1] ?? S.nav[i - 1]; toggleHide(id); if (S.drawer) { if (S.nav.includes(S.drawer.id)) return; next != null ? (setURL("#job/" + next, false), openDrawer(next)) : closeDrawer(); } else if (!S.nav.includes(id)) setCur(next ?? null); }
      else if (k === "o") { const j = S.byId.get(id); if (j) window.open(safeUrl(j.url), "_blank", "noopener"); }
    }
  });
}
async function refreshDrawerEvents() {
  if (!S.drawer || !S.drawer.d) return;
  const id = S.drawer.id;
  try { const d = await B.detail(id); if (S.drawer && S.drawer.id === id && $("#note") !== document.activeElement) { S.drawer.d = d; renderDrawerDetail(); } } catch (e) { /* keep what is shown */ }
}

// ═════════════ boot ═════════════
async function load() {
  const st = await B.stats();
  ingestStats(st);
  S.readonly = st.role === "standby";
  renderCrawl();
}
async function boot() {
  applyTheme(); buildSide(); bind();
  route(location.hash || "#jobs", true);
  try {
    await load();
    await showTab();
    if (S.pendingJob != null) { openDrawer(S.pendingJob); S.pendingJob = null; }
  } catch (e) {
    console.error(e);
    $("#list").innerHTML = `<div class="empty">${I.empty}<h3>加载失败</h3><p>${esc(e.message)}</p><button class="btn primary" onclick="location.reload()">重试</button></div>`;
    $("#count").textContent = "";
    return;
  }
  if (B === RealBackend) setInterval(async () => {          // keep the crawl status fresh; offer to refresh the list when new data came in
    try {
      const st = await B.stats(), sig = (s) => (s.sources || []).map((x) => (x.last_run ? x.last_run.id + x.last_run.status : "")).join(",");
      const changedRuns = sig(st) !== sig(S.stats);
      const synced = st.synced_at !== S.stats.synced_at;      // a standby gets new data by syncing, not by crawling
      ingestStats(st);
      setReadonly(st.role === "standby"); renderCrawl();
      if ((changedRuns || synced) && !S.sources.some((x) => x.last_run && x.last_run.status === "running")) toast(synced && !changedRuns ? "备机刚同步了新数据" : "抓取到了新数据", "刷新列表", () => update({ keep: true, noScroll: true }), 20000);
    } catch (e) { /* offline for a moment */ }
  }, 60000);
  setInterval(renderCrawl, 60000);
  // AI review progress: every 30 s while its tab is open; otherwise once a minute, and only while a run is going
  loadReview();
  let tick = 0;
  setInterval(() => { tick++; if (document.hidden) return; if (S.tab === "review" || (reviewActive() && tick % 2 === 0)) loadReview(); }, 30000);
}
// handy in the console and for the test suite
window.JT = { S, P, B, Search, update, goPage, fetchAll, freshFilters };
// a mock backend can answer api/list with these same display rules and search
window.JT_LIB = { prep, makeSearch, decodeFilters, DAY, MARKED, POSTED, FOUND, ARR };
boot();
})();
