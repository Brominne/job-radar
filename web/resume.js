/* Resume matching: the "简历匹配" tab (#resumes) and the resume-mode parts of the job list.
   A resume is uploaded here (POST api/resumes); the desktop runner (jobtracker/match/runner.py) has Claude read it
   once and the local model judge every posting. Opening a resume shows the normal job list with ?resume=<id>:
   jobtracker/listing.py adds each row's fit, the side panel gets a fit filter, the drawer a fit section.
   app.js calls window.JT_RESUME: name(id), pill(fit), drawerSection(fit), render(). */
(function () {
  "use strict";
  const FIT = { strong: "强匹配", good: "值得投", weak: "偏弱", no: "不匹配", excluded: "规则排除", none: "未匹配" };
  const FIT_ORDER = ["strong", "good", "weak", "no", "excluded"];
  const LEVEL = { 0: "实习", 1: "入门", 2: "中级", 3: "高级", 4: "Staff / 经理", 5: "Senior Staff", 6: "Principal / 总监" };
  const LFIT = { exact: "级别相当", stretch_up: "高一档（可以够一够）", overqualified: "低一档", mismatch: "不在你的规则内" };
  const DFIT = { direct: "方向对口", adjacent: "方向相邻", distant: "方向较远" };
  const MV = { strong: "看好", good: "值得一试", weak: "偏弱", no: "不看好" };
  const STX = { met: "满足", partial: "部分", missing: "缺" };
  const STATUS = { uploaded: "等待解析", parsing: "Claude 正在读简历", matching: "本地模型匹配中", ready: "已完成", queued: "等待重新匹配", error: "出错" };
  const FAMILY = { "software-engineer": "软件工程", "hardware-engineer": "硬件工程", "data-scientist": "数据科学", "data-analyst": "数据分析",
    "product-manager": "产品经理", "product-designer": "产品设计", "technical-program-manager": "技术项目经理", "solution-architect": "解决方案 / 售前" };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const nf = (n) => Number(n || 0).toLocaleString("en-US");
  const $ = (s, el = document) => el.querySelector(s);
  const R = { items: [], role: "primary", loaded: false, err: "", timer: 0, open: new Set() };
  const names = new Map();

  const fmtDT = (iso) => {
    if (!iso) return "";
    const d = new Date(iso);
    return Number.isNaN(+d) ? "" : `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  };

  async function load() {
    try {
      const r = await fetch("api/resumes", { cache: "no-store" });
      if (!r.ok) throw new Error(String(r.status));
      const d = await r.json();
      R.items = d.items || []; R.role = d.role || "primary"; R.err = "";
      for (const it of R.items) names.set(String(it.id), it.name);
    } catch (e) { R.err = e.message; }
    R.loaded = true;
  }

  async function post(path, body) {
    const r = await fetch("api/" + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    let d = null; try { d = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) throw new Error((d && d.error) || String(r.status));
    return d;
  }

  // the resume's job list: its job families (list_family "" = the list's default, the technical families)
  const listHash = (it, fit) => `#jobs?resume=${it.id}${it.list_family ? "&family=" + it.list_family : ""}${fit ? "&fit=" + fit : ""}`;

  function progressHTML(it) {
    const p = it.progress || {};
    if (it.status === "matching" && p.total) {
      const pct = Math.min(100, Math.round((100 * (p.done || 0)) / p.total));
      return `<div class="rs-prog"><div class="rs-bar"><i style="width:${pct}%"></i></div>
        <span>${nf(p.done)} / ${nf(p.total)}（${pct}%）${p.phase ? " · " + esc(p.phase) : ""}${p.eta_min != null ? ` · 约 ${p.eta_min} 分钟` : ""}</span></div>`;
    }
    if (it.status === "error") return `<div class="rs-err">${esc(it.error || "出错了")}</div>`;
    if (it.status !== "ready" && p.phase) return `<div class="rs-prog"><span>${esc(p.phase)}</span></div>`;
    if (it.status === "uploaded") return `<div class="rs-prog"><span>台式机上的匹配程序几分钟内会接手（先由 Claude 读简历，再由本地模型逐个职位判断）</span></div>`;
    return "";
  }

  function prefsHTML(it) {
    const p = it.prefs || {};
    const lv = p.std_level != null ? +p.std_level : (it.facts || {}).std_level;
    return `<form class="rs-prefs" data-id="${it.id}">
      <label>按哪个级别匹配<select name="std_level">${[1, 2, 3, 4, 5].map((v) => `<option value="${v}"${v === lv ? " selected" : ""}>L${v} ${LEVEL[v]}</option>`).join("")}</select></label>
      <label>职位最多要求几年经验也愿意投<input name="max_years_required" type="number" min="1" max="15" value="${esc(p.max_years_required ?? 4)}"></label>
      <label class="ck"><input name="accept_management" type="checkbox"${p.accept_management ? " checked" : ""}> 接受带人管理岗</label>
      <div class="rs-pa"><button class="btn primary" type="submit">保存并重新匹配</button><button class="btn ghost" type="button" data-act="prefs">取消</button></div>
      <p class="hint">保存后会按新规则把全部技术类职位重新判断一遍（本机 GPU 一两个小时，进度显示在这张卡片上）。</p>
    </form>`;
  }

  function cardHTML(it) {
    const f = it.facts || {}, p = it.prefs || {}, c = it.counts || {}, ro = R.role !== "primary";
    const lv = p.std_level != null ? +p.std_level : f.std_level;
    const facts = [
      lv != null ? `L${lv} ${LEVEL[lv] || ""}` : "",
      f.years_exp != null ? `${f.years_exp} 年全职经验` : "",
      p.max_years_required != null ? `最多接受要求 ${p.max_years_required} 年的职位` : "",
      FAMILY[f.job_family] || f.job_family || "",
      p.accept_management ? "接受管理岗" : "",
    ].filter(Boolean);
    const total = FIT_ORDER.reduce((s, k) => s + (c[k] || 0), 0);
    const st = STATUS[it.status] || it.status;
    const added = (it.progress || {}).added;
    const when = it.status === "ready" && it.matched_at ? ` · ${fmtDT(it.matched_at)} ${added ? `自动补上 ${nf(added)} 个新职位` : "更新"}` : "";
    return `<article class="rs-card" data-id="${it.id}">
      <div class="rs-top"><h3><a href="${listHash(it)}">${esc(it.name)}</a></h3><span class="rs-st st-${esc(it.status)}">${esc(st)}${when}</span></div>
      ${it.summary ? `<p class="rs-sum">${esc(it.summary)}</p>` : ""}
      ${facts.length ? `<div class="rs-facts">${facts.map((x) => `<span>${esc(x)}</span>`).join("")}</div>` : ""}
      ${(it.skills || []).length ? `<div class="rs-skills">${it.skills.map((x) => `<span class="tag">${esc(x)}</span>`).join("")}</div>` : ""}
      ${total ? `<div class="rs-fits">${FIT_ORDER.map((k) => `<a class="rs-fit fit-${k}" href="${listHash(it, k)}" title="只看${FIT[k]}"><b>${nf(c[k])}</b><span>${FIT[k]}</span></a>`).join("")}</div>` : ""}
      ${progressHTML(it)}
      <div class="rs-act">
        <a class="btn primary" href="${listHash(it)}">查看匹配职位${total ? `（${nf(total)}）` : ""}</a>
        ${ro ? "" : `<button class="btn" data-act="prefs">调整偏好</button><button class="btn ghost" data-act="rematch" title="按当前偏好把全部技术类职位重新判断一遍">重新匹配</button>`}
        ${it.has_file ? `<a class="btn ghost" href="api/resumes/${it.id}/file" target="_blank" rel="noopener">原文件</a>` : ""}
        ${ro ? "" : `<button class="btn ghost rs-del" data-act="delete">删除</button>`}
      </div>
      ${R.open.has(it.id) && !ro ? prefsHTML(it) : ""}
    </article>`;
  }

  function draw() {
    const el = $("#view-resumes");
    if (!el) return;
    const ro = R.role !== "primary";
    el.innerHTML = `<div class="rs-wrap">
      <div class="rs-head"><div><h2>简历匹配</h2>
        <p>上传 PDF 简历后，Claude 读一次简历（只留下技能、经历和级别，不保留姓名和联系方式），再由台式机 GPU 上的本地模型把技术类职位逐个判断一遍；
        每张卡片点进去就是职位列表，每个职位标着适配度，可以按适配度筛选。新抓到的职位经 AI 审核分好类后（约每 5 小时一轮）自动补上，不用手动。</p></div>
        ${ro ? `<span class="rs-ro">只读备机：上传和修改请到主站</span>` : `<label class="btn primary rs-up">上传简历（PDF）<input type="file" accept="application/pdf,.pdf" hidden></label>`}
      </div>
      <div class="rs-msg" id="rsMsg">${R.err ? "加载失败：" + esc(R.err) : ""}</div>
      ${!R.loaded ? `<div class="rs-empty">加载中…</div>` : R.items.length ? R.items.map(cardHTML).join("") : `<div class="rs-empty">还没有简历。上传一份 PDF 开始。</div>`}
    </div>`;
  }

  function schedule() {
    clearTimeout(R.timer);
    const busy = R.items.some((it) => it.status !== "ready" && it.status !== "error");
    if (busy && window.JT && JT.S.tab === "resumes") R.timer = setTimeout(async () => { await load(); if (JT.S.tab === "resumes") { draw(); schedule(); } }, 15000);
  }

  async function render() {
    if (!R.loaded) draw();
    await load();
    draw();
    schedule();
  }

  function msg(text, bad) { const m = $("#rsMsg"); if (m) { m.textContent = text; m.classList.toggle("bad", !!bad); } }

  function readFile(file) {
    return new Promise((ok, fail) => {
      const fr = new FileReader();
      fr.onload = () => ok(String(fr.result).split(",")[1] || "");
      fr.onerror = () => fail(fr.error || new Error("读取文件失败"));
      fr.readAsDataURL(file);
    });
  }

  document.addEventListener("change", async (e) => {
    const inp = e.target.closest && e.target.closest(".rs-up input[type=file]");
    if (!inp || !inp.files || !inp.files[0]) return;
    const file = inp.files[0];
    inp.value = "";
    if (file.size > 6 * 1024 * 1024) { msg("文件太大（上限约 6 MB）", true); return; }
    msg("上传中…");
    try {
      const data = await readFile(file);
      await post("resumes", { name: file.name.replace(/\.pdf$/i, ""), file_name: file.name, data });
      msg("已上传。台式机上的匹配程序几分钟内会接手。");
      await render();
    } catch (err) { msg("上传失败：" + err.message, true); }
  });

  document.addEventListener("click", async (e) => {
    const b = e.target.closest && e.target.closest("#view-resumes [data-act]");
    if (!b) return;
    const card = b.closest(".rs-card"), id = card && +card.dataset.id;
    if (!id) return;
    const act = b.dataset.act;
    if (act === "prefs") { if (R.open.has(id)) R.open.delete(id); else R.open.add(id); draw(); return; }
    try {
      if (act === "rematch") {
        if (!confirm("按当前偏好把全部技术类职位重新判断一遍（本机 GPU 一两个小时）？")) return;
        await post(`resumes/${id}/rematch`);
      } else if (act === "delete") {
        if (!confirm("删除这份简历、它的匹配结果和上传的文件？")) return;
        await post(`resumes/${id}/delete`);
      }
      await render();
    } catch (err) { msg("操作失败：" + err.message, true); }
  });

  document.addEventListener("submit", async (e) => {
    const form = e.target.closest && e.target.closest("form.rs-prefs");
    if (!form) return;
    e.preventDefault();
    const id = +form.dataset.id, fd = new FormData(form);
    const prefs = { std_level: +fd.get("std_level"), max_years_required: +fd.get("max_years_required"), accept_management: fd.get("accept_management") === "on" };
    try {
      await post(`resumes/${id}`, { prefs });
      R.open.delete(id);
      await render();
      msg("已保存，等待重新匹配。");
    } catch (err) { msg("保存失败：" + err.message, true); }
  });

  // ---------------------------------------------------------------- the job list in resume mode
  function pill(f) {
    const k = f.fit || "none";
    const score = (k === "strong" || k === "good" || k === "weak" || k === "no") && f.score != null ? ` ${Math.round(f.score)}` : "";
    const tip = k === "excluded" ? `规则排除：${(f.blockers || [])[0] || ""}${f.model_verdict ? `；模型看法：${MV[f.model_verdict] || f.model_verdict}` : ""}` : (f.reason || FIT[k]);
    return `<span class="pill fitp fit-${esc(k)}" title="${esc(tip)}">${FIT[k] || k}${score}</span>`;
  }

  function drawerSection(f) {
    const k = f.fit || "none";
    if (k === "none") return `<div class="sec fitsec"><h3>简历适配度 ${pill(f)}</h3><p class="hint">这个职位还没匹配：只匹配技术类职位；新职位 AI 审核完后下一轮自动补上；没有职位描述正文的职位不做匹配。</p></div>`;
    const reqs = f.requirements || [];
    const kv = [["级别", LFIT[f.level_fit] || "—"], ["方向", DFIT[f.domain_fit] || "—"]];
    if (k === "excluded" && f.model_verdict) kv.push(["模型看法（不管规则）", MV[f.model_verdict] || f.model_verdict]);
    if (f.score != null && k !== "excluded") kv.push(["得分", `${Math.round(f.score)} / 100`]);
    return `<div class="sec fitsec fit-${esc(k)}"><h3>简历适配度 ${pill(f)}</h3>
      ${f.reason ? `<p class="fit-reason">${esc(f.reason)}</p>` : ""}
      ${(f.blockers || []).length ? `<div class="fit-block"><b>${k === "excluded" ? "被你的规则排除" : "硬伤"}</b>${f.blockers.map((x) => `<span>${esc(x)}</span>`).join("")}</div>` : ""}
      <div class="kv"><div class="kvi">${kv.map(([a, b]) => `<div><div class="k">${esc(a)}</div><div class="v">${esc(b)}</div></div>`).join("")}</div></div>
      ${reqs.length ? `<ul class="fit-reqs">${reqs.map((q) => `<li><span class="st ${esc(q.status)}">${esc(STX[q.status] || q.status)}</span><span class="rq">${esc(q.req)}${q.kind === "nice" ? "<small>加分项</small>" : ""}${q.note ? `<small>${esc(q.note)}</small>` : ""}</span></li>`).join("")}</ul>` : ""}
      <p class="infer">本地模型 qwen3:14b 按简历判断${f.matched_at ? "，" + esc(fmtDT(f.matched_at)) : ""}；仅供参考。</p></div>`;
  }

  window.JT_RESUME = { render, pill, drawerSection, name: (id) => names.get(String(id)) || `简历 #${id}` };
  load().then(() => {                       // the list chip shows the resume's name, not its number
    if (window.JT && JT.S && JT.S.f && JT.S.f.resume && JT.S.ready && typeof JT.update === "function") JT.update({ keep: true, noScroll: true });
  });
})();
