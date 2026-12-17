"""Render the diagnostics (training.salary.diagnose) as docs/salary-diagnostics.md. Numbers only come from `res`."""
from __future__ import annotations

import math

from . import taxonomy as T

ZH = T.FAMILY_ZH
GZH = T.GROUP_ZH
LEVEL_ROWS = [(1, "入门", "0–2 年"), (2, "中级", "2–5 年"), (3, "高级 Senior", "5–8 年"), (4, "Staff", "8–12 年"),
              (5, "Senior Staff", "10–15 年"), (6, "Principal", "12 年以上")]


def table(head: list[str], rows: list[list], align: str | None = None) -> str:
    al = align or ("l" + "r" * (len(head) - 1))
    sep = ["---" if a == "l" else "---:" for a in al]
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(sep) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in r) + " |")
    return "\n".join(out)


def p0(x) -> str:
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{100 * x:.0f}%"


def x2(v) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{math.exp(v):.2f}"


def ci2(ci) -> str:
    return "—" if not ci else f"{math.exp(ci[0]):.2f}–{math.exp(ci[1]):.2f}"


def bias(v) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{100 * (math.exp(v) - 1):+.0f}%"


def k(v) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v / 1000:.0f}k"


def fam(f: str) -> str:
    return ZH.get(f, f)


def render(res: dict) -> str:
    A, B, Btc, C, D, E, F, Y = (res[x] for x in ("us", "ratio", "ratio_tc", "tc", "family", "coverage", "sg", "yoe"))
    meta, stats, base = res["meta"], res["stats"], res["sg_only"]
    cv = {row["model"]: row for row in B["cv"]}
    names = [row["model"] for row in B["cv"]]
    const, lvl, famm, grp, comp, slope = (cv[n] for n in names)
    cg = B["coef_group_model"]
    names_ = res.get("names", {})

    def nm(c):
        return names_.get(c, c)

    o = []
    w = o.append

    w("# Job Radar 薪资诊断报告\n")
    w(f"生成时间 {meta['generated_at']}。数据：职位库快照 {meta['jobs_snapshot']}，Levels.fyi 数据 {meta['levels_pulled']} 拉取。"
      f"汇率按 1 美元 = {meta['fx']} 新元（近 12 个月均值）。\n")
    w("本报告由 `python -m training.salary.diagnose` 生成。数据或规则变了就重跑，不要手改里面的数字。"
      "表格和数字每次重跑都会更新；解释原因的句子是按 2026-12-04 这次的结果写的，重跑后需要人再核对一遍。\n")
    w("几个说法先讲清楚：\n")
    w("- **Base**：年基本工资，不含股票和奖金。本报告估的都是 Base。\n"
      "- **总包**：Base + 每年到手的股票 + 奖金。\n"
      "- **标准职级**：把各公司自己的职级统一到一把尺子上，1 入门、2 中级、3 高级（Senior）、4 Staff、5 Senior Staff、6 Principal、7 Distinguished；"
      "管理岗按薪资大致对齐到同一把尺子（一线经理约等于 4）。\n"
      "- **平均误差**：估算值和真实值相差的百分比，取绝对值后求平均。\n"
      "- **留出检验**：把一部分数据藏起来，用剩下的数据算系数，再去预测藏起来的那部分。下面所有误差都是这样测的，不是拿同一份数据自己验自己。\n")

    # ---------------------------------------------------------------- conclusions
    core, named, var = A["core"], A["named"], A["variable_pay"]
    w("## 结论\n")
    w(f"1. **Levels 的美国 Base 数据可信。** 拿它和美国雇主在招聘贴上写明的薪资区间比，{core['n']} 个职位（{core['companies']} 家公司）里，"
      f"{p0(core['inside'])} 的 Levels 数字落在雇主区间内，相对区间中点整体只偏 {bias(core['bias'])}，平均误差 {p0(core['mae'])}。"
      f"只看标题职级词和 Levels 职级名能直接对上的 {named['n']} 个职位，平均误差 {p0(named['mae'])}。\n")
    w(f"2. **新加坡/美国的比例是一条曲线，不是常数。** 全行业用一个比例（中位数 {B['raw_median_ratio']:.2f}）去换算，"
      f"平均误差 {p0(const['company']['mae'])}，只有 {p0(const['company']['within20'])} 的格子误差在 ±20% 以内。"
      f"加上职级、岗位大类、公司类型后降到 {p0(grp['company']['mae'])}；再加上这家公司自己的系数，降到 {p0(comp['family']['mae'])}"
      f"（{p0(comp['family']['within20'])} 在 ±20% 以内）。单独看每个因素，公司自己的作用最大，岗位大类和公司类型其次，职级最小；"
      "而且职级的影响各家公司不一样（Google、Amazon 随职级明显上升，TikTok 基本持平）。\n")
    w(f"3. **“美国数据 × 系数”比只用新加坡数据好得多。** 对一家没有新加坡数据的公司，用其他公司的新加坡数据直接估，平均误差 {p0(base['mae'])}；"
      f"用它自己的美国数据乘系数，平均误差 {p0(grp['company']['mae'])}。\n")
    w(f"4. **新加坡端到端检验结果不错，但样本很偏。** 库里以新币写明薪资的 {F['n']} 个新加坡职位中，{F['n_estimated']} 个能估，"
      f"其中 {p0(F['all']['inside'])} 的估算落在雇主区间内，平均误差 {p0(F['all']['mae'])}。但这 {F['n_estimated']} 个里 "
      f"{F['by_company'].get('amd', {}).get('n', 0)} 个是 AMD，只能说明方法在 AMD 上成立。\n")
    w(f"5. **估算范围定为固定薪资的技术类岗位。** 销售类（销售、售前、客户成功）和非技术岗位暂不估：前者的公开薪资多是含提成的目标收入，"
      f"后者在新加坡没有任何数据可校准。{E['n_todo']} 个没写薪资的新加坡在招职位（不含实习和合同工）里，{E['n_in_scope']} 个属于技术类，"
      f"其中 {E['n_grounded']} 个（{p0(E['n_grounded'] / max(E['n_in_scope'], 1))}）现在能给出估算。技术类里估不了的主要是两种："
      f"{E['outcome'][NO_DATA]} 个所在公司没有任何薪资数据，{E['outcome'][NO_LEVEL]} 个职位本身看不出职级。\n")
    w("6. **最大的短板不是系数，而是三件事：** 职位的职级判断（标题和年限推出来的职级和薪资对应的职级，只有一半能对到半级以内）；"
      "非技术岗位在新加坡没有任何数据可校准；本土公司和银行完全没有数据。详见第 9 节。\n")

    # ---------------------------------------------------------------- 1 data
    w("## 1. 数据\n")
    w("所有来源整理进同一张样本表 `salary_samples`（在 `salary.db` 里）：\n")
    s = stats
    w(table(["来源", "新加坡", "美国", "说明"], [
        ["Levels.fyi 分职级汇总", s.get("levels_aggregate SG", 0), s.get("levels_aggregate US", 0),
         "一个格子 = 一家公司 × 岗位大类 × 职级 × 地区；给 Base、股票、奖金的均值和总包分位数，不给样本数；新加坡数字已被换成美元"],
        ["Levels.fyi 个人单点", s.get("levels_raw SG", 0), s.get("levels_raw US", 0), "带工作年限；免费额度只拿到这些"],
        ["招聘贴写明的薪资区间", s.get("posting SG", 0), s.get("posting US", 0), "只收币种和工作地点一致的年薪或月薪；实习、时薪、币种对不上的不收"],
    ], "lrrl"))
    w("")
    w(f"- 美国数字里，Levels 的“全美”和“湾区”两个口径都拉了。两者 Base 中位数只差 {100 * (meta['ba_us'] - 1):+.0f}%，下面统一用“全美”。\n"
      f"- 新加坡带薪资的招聘贴里，有 {meta['sg_usd_skipped']} 个职位地点是新加坡、薪资却是美元（Coinbase、Squarepoint 等，写的其实是美国的区间），没有收。\n"
      f"- 岗位大类目前用**标题关键词临时分类**（AI 审核还没有这个字段），共 {len(T.FAMILIES)} 类，其中 10 类和 Levels 的分类一致。"
      f"新加坡需估算的职位里约 {p0(E['n_in_scope'] / max(E['n_todo'], 1))} 属于估算范围内的技术类岗位。\n")
    lm = meta["level_map"]
    w("**职级对照表**（`level_map`，{} 行，{} 家公司）。做法是三样东西一起拟合：职级名称（“Senior”几乎在所有公司都指同一级，权重最大）、"
      "相邻职级的总包涨幅（每升一级，总包中位数约涨 {}）、少数几家职级代号看不出含义的公司按公开的对照关系手工设定"
      "（{}）。各行的依据：{}。完整对照表见 `level_map.csv`。\n".format(
          lm["rows"], lm["companies"], p0(math.exp(float(meta["beta_global"])) - 1), "、".join(lm["known"]),
          "，".join(f"{kk} {v} 行" for kk, v in lm["methods"].items())))

    # ---------------------------------------------------------------- 2 US validation
    w("## 2. Levels 的美国数据准不准\n")
    w("做法：对每个写了薪资区间的美国职位，按公司、岗位大类、职级找到 Levels 对应的 Base，看它落在雇主区间的什么位置。"
      "职位的职级只用标题里的职级词和要求年限来定，不看薪资。\n")
    w(f"美国带薪资的职位共 {A['n_us_postings']} 个，能比的 {A['n_compared']} 个。不能比的原因：\n")
    w(table(["原因", "职位数"], [[kk, v] for kk, v in sorted(A["not_comparable"].items(), key=lambda kv: -kv[1])]))
    w("")
    bm = A["by_method"]
    rows = [["固定薪资岗位合计", core["n"], core["companies"], bias(core["bias"]), p0(core["mae"]), p0(core["inside"]), p0(core["inside10"])]]
    for key, lab in (("title", "　其中：标题里写了职级"), ("years", "　其中：只能靠要求年限")):
        if key in bm:
            v = bm[key]
            rows.append([lab, v["n"], v["companies"], bias(v["bias"]), p0(v["mae"]), p0(v["inside"]), p0(v["inside10"])])
    rows.append(["标题职级词和 Levels 职级名直接对上", named["n"], named["companies"], bias(named["bias"]), p0(named["mae"]), p0(named["inside"]), "—"])
    rows.append(["销售、售前、客户成功（另算）", var["n"], var["companies"], bias(var["bias"]), p0(var["mae"]), p0(var["inside"]), p0(var["inside10"])])
    w(table(["口径", "职位数", "公司数", "Levels 相对区间中点", "平均误差", "落在雇主区间内", "落在区间外扩 10% 内"], rows))
    w("")
    w(f"- **固定薪资的岗位，Levels 很准。** 整体只比区间中点高 {bias(core['bias'])}，也就是 Levels 的平均 Base 落在雇主区间中点略偏上的位置，这符合常理。\n"
      f"- **销售、售前这类岗位不能这样比。** 雇主写的区间多半是含提成的目标收入，Levels 的 Base 比它低 {bias(var['bias']).lstrip('-')} 左右是正常的。"
      "所以这几类岗位的招聘贴区间不能当 Base 用，样本表里已打上 `variable-pay` 标记。\n"
      f"- **只靠年限定职级时，误差明显变大**（{p0(bm.get('years', {}).get('mae'))} 对 {p0(bm.get('title', {}).get('mae'))}）。这是职级判断的误差，不是 Levels 的误差。\n")
    w("分公司看（固定薪资岗位，职位数 10 个以上的）：\n")
    rows = [[nm(c), v["n"], bias(v["bias"]), p0(v["mae"]), p0(v["inside"])]
            for c, v in sorted(A["by_company"].items(), key=lambda kv: -kv[1]["n"]) if v["n"] >= 10]
    w(table(["公司", "职位数", "Levels 相对区间中点", "平均误差", "落在雇主区间内"], rows))
    w("")
    notes = []
    mg, oa = A["by_company"].get("mongodb"), A["by_company"].get("openai")
    if mg and mg["bias"] > 0.14:
        notes.append("MongoDB 偏高是因为它的区间下限写得很低（例如 126k–248k），中点被拉低，实际上多数仍在区间内。")
    if oa and oa["mae"] > 0.14:
        notes.append("OpenAI 误差大是因为它的标题几乎不写职级，只能靠年限。")
    if notes:
        w("".join(notes) + "\n")
    ld = A["level_delta"]["all"]
    w("**职位的职级判断有多准。** 反过来用薪资推：雇主区间的中点对应这家公司 Levels 阶梯上的哪一级，再和标题、年限推出来的职级比。"
      f"{ld['n']} 个职位里，两者相差半级以内的占 {p0(ld['within_half'])}，一级以内的占 {p0(ld['within_one'])}。"
      "这是目前整条链路里最弱的一环。\n")
    by = A["level_delta"]["by_years"]
    if by:
        w("要求年限和薪资对应职级的关系（只靠年限定级的职位）：\n")
        w(table(["要求年限", "职位数", "薪资对应的职级（均值）"], [[kk, v["n"], f"{v['implied_mean']:.1f}"] for kk, v in by.items()]))
        w("")
        w("可以看到，要求年限超过 5 年以后，职级基本不再跟着年限涨：写“8 年以上”的职位，薪资通常还是高级（3–4 级），不是 Staff。"
          "年限折算职级的公式已按这个结果校准（`taxonomy.level_from_years`），所以上表“只能靠要求年限”那一行的误差略偏乐观。\n")

    LC = res.get("level_check")
    if LC:
        w("### 2.1 职级用规则判断还是用 AI 判断\n")
        w(f"拿 {LC['n']} 个写了薪资的美国技术类职位做检验：把职位描述里的薪资删掉，分别让标题/年限规则、Opus（标注用的老师模型）、"
          "微调后的本地审核模型给出标准职级，再看按这个职级查出来的 Base 和雇主区间差多少。\n")
        cm = LC["common"]
        zh = {"rules": "标题和年限的规则", "opus": "Opus", "model": "本地审核模型（v3）"}
        rows = [[zh[n], v["n"], p0(v["mae"]), p0(v["inside"]), p0(v["level_within_half"]), p0(v["level_within_one"])] for n, v in cm.items()]
        w(table(["职级来源", "职位数", "平均误差", "落在雇主区间内", "职级与薪资对应的职级差半级以内", "差一级以内"], rows))
        w("")
        w("上表只算三种方法都能给出职级的职位。结论：**标题或年限已经写清楚时，AI 并不比规则准**，三者几乎一样。\n")
        nr = LC["no_rule_level"]
        mv = LC.get("model_vs_opus") or {}
        if nr.get("n"):
            o_, m_ = nr.get("opus"), nr.get("model")
            w(f"AI 的用处在规则判断不了的地方。标题没有职级词、也没写年限的 {nr['n']} 个职位，规则给不出职级，"
              + (f"Opus 能给出估算的有 {o_['n']} 个：平均误差 {p0(o_['mae'])}，整体偏低 {p0(1 - math.exp(o_['bias']))}。" if o_ else "")
              + (f"本地模型 {m_['n']} 个：平均误差 {p0(m_['mae'])}，偏低 {p0(1 - math.exp(m_['bias']))}。" if m_ else "")
              + "偏低是因为这类职位只能按职责范围猜，而拿不准时规则是往低里定。所以线上的做法是：这类职位的估算区间从 AI 给的职级一直覆盖到高一级，并把误差放宽。\n")
        if mv:
            w(f"另外，岗位大类用 AI 判断明显更好：本地模型和 Opus 的一致率是 {p0(mv['family'])}，标题关键词规则只有 {p0(LC['rules_family_agree'])}；"
              f"规则当成技术岗的职位里有 {p0(LC['rules_scope_wrong'])} 其实不是（多为销售、售前），这些靠 AI 的岗位大类字段剔除。"
              f"本地模型的职级和 Opus 完全一致的占 {p0(mv['level_exact'])}，差一级以内 {p0(mv['level_within_one'])}。\n")
        w("据此，线上估算的取值顺序是：岗位大类和路线用 AI 的；职级在标题有职级词时用规则，否则用 AI 的。\n")

    # ---------------------------------------------------------------- 3 ratio
    w("## 3. 新加坡/美国系数：是曲线，不是常数\n")
    w(f"数据：Levels 上同一家公司、同一岗位大类、同一职级，新加坡和美国都有数据的格子，共 {B['n_pairs']} 对，来自 {B['n_companies']} 家公司。"
      f"每对算一个比例 = 新加坡 Base ÷ 美国 Base。原始比例的中位数是 {B['raw_median_ratio']:.2f}，"
      f"但从 {B['raw_p10_p90'][0]:.2f} 到 {B['raw_p10_p90'][1]:.2f} 都有（第 10 到第 90 百分位）。\n")
    w("### 3.1 哪些因素真的有用\n")
    w("逐步往模型里加因素，每一步都用留出检验看误差降了多少。三种留出方式对应三种实际情况：\n")
    w("- **留出整家公司**：这家公司在新加坡完全没有数据，只能用别的公司的规律；\n"
      "- **留出一个岗位大类**：这家公司在新加坡有别的岗位的数据（比如有工程师的，没有产品经理的）；\n"
      "- **留出一个格子**：这家公司同岗位的其他职级有数据。\n")
    rows = []
    for row in B["cv"]:
        r = [row["model"]]
        for sch in ("company", "family", "cell"):
            v = row[sch]
            r.append("同上一行" if v is None else f"{p0(v['mae'])}（{p0(v['within20'])}）")
        rows.append(r)
    w(table(["模型", "留出整家公司", "留出一个岗位大类", "留出一个格子"], rows))
    w("")
    w("表中数字是“平均误差（误差在 ±20% 以内的格子占比）”。模型里“往平均值收缩多少”这个强度，是在同一套留出检验里从 3 个候选值中挑的，"
      "所以这些误差会略偏乐观。\n")
    w(f"- **职级**单独的作用很小（{p0(const['company']['mae'])} → {p0(lvl['company']['mae'])}），但方向稳定，见 3.2。\n"
      f"- **岗位大类**作用大（→ {p0(famm['company']['mae'])}）。\n"
      f"- **公司类型**再降一点（→ {p0(grp['company']['mae'])}）。\n"
      f"- **公司自己的系数**是最有用的一步（→ {p0(comp['family']['mae'])}），前提是这家公司在新加坡至少有一些数据。\n"
      f"- 给每家公司再配一条自己的职级斜率，几乎没有改善（{p0(comp['family']['mae'])} → {p0(slope['family']['mae'])}），数据撑不起来，不采用。\n")
    w("上表是按顺序逐个加的，后加的因素会吃亏。每个因素单独加（留出一个格子）的效果：\n")
    w(table(["模型", "平均误差", "±20% 以内"], [[kk, p0(v["mae"]), p0(v["within20"])] for kk, v in B["single"].items()]))
    w("")
    w("单独看，公司自己的系数作用最大，岗位大类和公司类型差不多，职级最小。\n")
    w(f"对照：不用美国数据，只拿其他公司的新加坡数据按职级、岗位、公司类型去估，留出整家公司的平均误差是 {p0(base['mae'])}"
      f"（±20% 以内 {p0(base['within20'])}）。所以这家公司自己的美国数据带来了很多信息。\n")

    w("### 3.2 系数表\n")
    w("公式（都是相乘）：\n")
    w("> 新加坡 Base = 这家公司同岗位同职级的美国 Base × 基准比例 × 职级系数 × 岗位系数 × 公司类型系数 × 公司自己的系数\n")
    ci = B["boot_ci"]
    w(f"**基准比例**（高级软件工程师，各类公司平均）：{x2(cg['intercept'])}，95% 区间 {ci2(ci.get('intercept'))}。\n")
    w("**职级**（软件工程师，各类公司平均）：\n")
    rows = []
    for lv, name, yrs in LEVEL_ROWS:
        rows.append([f"{lv} {name}", yrs, x2(B["curve"][lv]), ci2(ci.get(f"curve:{lv}"))])
    w(table(["标准职级", "对应的大致工作年限", "新加坡/美国 Base 比例", "95% 区间"], rows, "llrr"))
    w("")
    sp = B["boot_share_positive"]
    w(f"职级越高，比例越高：高级以下每升一级约 {bias(cg.get('level:slope_below_senior', 0))}，"
      f"高级以上每升一级约 {bias(cg.get('level:slope_below_senior', 0) + cg.get('level:extra_slope_above_senior', 0))}。"
      f"按公司重抽样 {meta['boot']} 次，高级以下斜率为正的占 {p0(sp.get('level:slope_below_senior'))}，方向基本可信；"
      f"高级以上的额外斜率为正的只占 {p0(sp.get('level:extra_slope_above_senior'))}，数据少，不确定。\n")
    sf = B["slope_fixed_pay_only"]
    w(f"去掉销售和售前（它们的数据噪声大）再拟合，高级以下的斜率是每级 {bias(sf['below'])}，高级以上基本没有额外斜率。"
      "所以稳妥的说法是：从入门到高级，比例逐级上升；高级以上是否继续上升，现有数据说不清。\n")
    w("**职级的影响各家公司不一样。** 软件工程师有 4 个以上配对职级的公司，逐级的比例如下：\n")
    rows = []
    for c, items in sorted(B["company_level_ratios"].items(), key=lambda kv: -(kv[1][-1][2] - kv[1][0][2])):
        rows.append([nm(c), " → ".join(f"{lvl} {r:.2f}" for lvl, _s, r in items)])
    w(table(["公司", "各职级的新加坡/美国 Base 比例（职级从低到高）"], rows, "ll"))
    w("")
    w("Google、Amazon、Autodesk 随职级明显上升，TikTok 基本持平，Micron 略降。"
      "模型里试过给每家公司配自己的职级斜率（3.1 最后一行），改善很小：斜率只有在这家公司新加坡数据够多时才学得出来，"
      "而那种情况下直接用它的新加坡数据就行了（第 6 节的第 ① 档）。\n")
    w("**工作年限**没有单独的系数。原因：Levels 的汇总数据不带年限，两地都有的个人单点数据一条也没有。年限目前只通过“年限 → 职级”间接起作用（上表第二列）。"
      f"手上 {Y['n']} 条新加坡个人单点里，1 级的年限中位数是 {Y['by_level'].get('1', {}).get('yoe_median', float('nan')):.0f} 年，"
      f"2 级 {Y['by_level'].get('2', {}).get('yoe_median', float('nan')):.1f} 年，3 级 {Y['by_level'].get('3', {}).get('yoe_median', float('nan')):.0f} 年，"
      f"4 级 {Y['by_level'].get('4', {}).get('yoe_median', float('nan')):.0f} 年，同一级内部年限跨度很大，不够拟合“同职级内年限越长比例越怎样”。\n")
    w("**岗位大类**（相对软件工程，再乘上去）：\n")
    rows = [[fam(kk[7:]), B["by_family_n"].get(kk[7:], 0), x2(v), ci2(ci.get(kk))] for kk, v in cg.items() if kk.startswith("family:")]
    rows.sort(key=lambda r: -float(r[2]))
    w(table(["岗位大类", "配对格子数", "系数", "95% 区间"], rows))
    w("")
    w("销售和售前的比例明显更高。原因是薪资结构不同：美国销售的 Base 占目标收入的比例低，新加坡的 Base 占比高，所以单看 Base，两地差距小。\n")
    w("**公司类型**：\n")
    rows = [[GZH.get(kk[6:], kk[6:]), B["by_group_n"].get(kk[6:], 0), x2(v), ci2(ci.get(kk))] for kk, v in cg.items() if kk.startswith("group:")]
    rows.sort(key=lambda r: -float(r[2]))
    w(table(["公司类型", "公司数", "系数", "95% 区间"], rows))
    w("")
    w("只有一两家公司的类型（银行、东南亚本土、中国出海），系数基本就是那一两家公司的情况，不能当作这一类公司的规律。\n")
    w("**各公司的最终比例**（高级软件工程师；已含公司类型和公司自己的系数）：\n")
    cr = res["company_ratio"]
    rows = [[nm(c), n, f"{r:.2f}"] for c, n, r in cr]
    w(table(["公司", "配对格子数", "新加坡/美国 Base 比例"], rows))
    w("")
    w("最高的是 {}，最低的是 {}。格子少的公司，系数被往同类公司的平均收缩过："
      "例如交易公司 DRW、HRT 的原始数据里两地几乎同薪，但各只有一两个格子，所以表里没有给到 1.0。\n".format(
          "、".join(nm(c) for c, _n, _r in cr[:3]), "、".join(nm(c) for c, _n, _r in cr[-3:])))
    ex = res.get("example")
    if ex:
        w(f"**算一个例子**：{ex['company']} {ex['level']}（{fam(ex['family'])}）。Levels 美国 Base {k(ex['us'])} 美元 × 比例 {ex['ratio']:.2f} = "
          f"{k(ex['pred'])} 美元，约合 {k(ex['pred'] * meta['fx'])} 新元/年。Levels 上它在新加坡的实际数字是 {k(ex['actual'])} 美元。\n")
    w("### 3.3 总包的比例\n")
    cgt = Btc["coef_group_model"]
    cvt = {row["model"]: row for row in Btc["cv"]}
    w(f"同样的方法用在总包上：基准比例 {x2(cgt['intercept'])}（Base 是 {x2(cg['intercept'])}），因为新加坡的股票占比低。"
      f"总包的比例更难估：最好的模型留出整家公司的平均误差是 {p0(cvt[names[3]]['company']['mae'])}，公司自己的系数也帮不上多少"
      f"（{p0(cvt[names[4]]['family']['mae'])}）。所以建议主输出只给 Base，总包用第 4 节的倍数给一个参考值。\n")

    # ---------------------------------------------------------------- 4 TC
    w("## 4. Base → 总包的倍数\n")
    w("倍数 =（Base + 股票 + 奖金）÷ Base，每家公司算一票后取中位数。技术路线（非管理）：\n")
    rows = []
    bl = C["by_level"]
    for band in ["1 入门", "2 中级", "3 高级", "4 Staff", "5 Senior Staff", "6+ Principal 以上"]:
        us, sg = bl.get(f"US|{band}"), bl.get(f"SG|{band}")
        rows.append([band,
                     f"{us['median']:.2f}（{us['p25']:.2f}–{us['p75']:.2f}）" if us else "—", p0(us["stock_share"]) if us else "—", us["n_companies"] if us else 0,
                     f"{sg['median']:.2f}（{sg['p25']:.2f}–{sg['p75']:.2f}）" if sg else "—", p0(sg["stock_share"]) if sg else "—", sg["n_companies"] if sg else 0])
    w(table(["标准职级", "美国倍数（25–75 分位）", "美国股票占总包", "公司数", "新加坡倍数（25–75 分位）", "新加坡股票占总包", "公司数"], rows))
    w("")
    w("职级越高、越在美国，股票占比越大。新加坡 Senior Staff 以上只有个位数公司，数字不稳。\n")
    w("按公司类型（3–4 级）：\n")
    bg = C["by_group"]
    groups = sorted({kk.split("|")[1] for kk in bg})
    rows = []
    for g in groups:
        us, sg = bg.get(f"US|{g}"), bg.get(f"SG|{g}")
        rows.append([GZH.get(g, g), f"{us['median']:.2f}" if us else "—", us["n_companies"] if us else 0,
                     f"{sg['median']:.2f}" if sg else "—", sg["n_companies"] if sg else 0])
    w(table(["公司类型", "美国倍数", "公司数", "新加坡倍数", "公司数"], rows))
    w("")
    w("未上市公司（OpenAI、Anthropic、Databricks、Stripe 等）的股票是纸面价值，倍数偏高，换算总包时要单独标注。\n")

    # ---------------------------------------------------------------- 5 family
    w("## 5. 岗位大类相对软件工程的系数\n")
    w("**来源一：Levels**（同公司、同地区、同标准职级，该岗位 Base ÷ 软件工程 Base；每家公司一票）：\n")
    Lv = D["levels"]
    rows = []
    for f_, v in sorted(Lv["US"].items(), key=lambda kv: -kv[1]["coef"]):
        sg = Lv["SG"].get(f_)
        loco = D["levels_loco"].get(f_)
        rows.append([fam(f_), x2(v["coef"]), ci2(v["ci"]), v["n_companies"],
                     x2(sg["coef"]) if sg else "—", ci2(sg["ci"]) if sg else "—", sg["n_companies"] if sg else 0,
                     p0(loco["mae"]) if loco else "—"])
    w(table(["岗位大类", "美国系数", "95% 区间", "公司数", "新加坡系数", "95% 区间", "公司数", "用系数推算的平均误差"], rows))
    w("")
    la = D["levels_loco_all"]
    w(f"最后一列是留出整家公司的检验：拿这家公司软件工程的 Base 乘岗位系数，去估它其他岗位的 Base。合计平均误差 {p0(la['mae'])}，"
      f"{p0(la['within20'])} 在 ±20% 以内。新加坡各岗位只有 {min(v['n_companies'] for v in Lv['SG'].values())}–"
      f"{max(v['n_companies'] for v in Lv['SG'].values())} 家公司，区间很宽，暂时用美国的系数。\n")
    P = D["postings"]
    w(f"**来源二：美国招聘贴**（{P['n']} 个职位、{P['companies']} 家公司；log(区间中点) = 公司 + 岗位大类 + 职级 + 城市）。"
      "它能给出 Levels 没有的非技术岗位：\n")
    rows = [[fam(f_), x2(v["coef"]), ci2(v["ci"]), v["n"], v["n_companies"],
             "区间含提成，不是 Base" if f_ in ("sales", "solution-architect", "customer-success") else ""]
            for f_, v in sorted(P["family"].items(), key=lambda kv: -kv[1]["coef"])]
    w(table(["岗位大类", "相对软件工程", "95% 区间", "职位数", "公司数", "备注"], rows, "lrrrrl"))
    w("")
    pc_ = D["postings_cv_fixed_pay"]
    w(f"留出检验（藏起一家公司的一个岗位大类，用它别的岗位和别家公司去估）：固定薪资岗位的平均误差 {p0(pc_['mae'])}，"
      f"{p0(pc_['inside'])} 落在雇主区间内。比用 Levels 阶梯（第 2 节，{p0(core['mae'])}）差一档，主要是职级判断的误差被放大了。\n")
    w("注意：这些是**美国**的岗位系数。非技术岗位在新加坡的比例很可能更低（工程岗按全球市场定价，运营、人力按本地市场定价），"
      "而新加坡没有任何非技术岗位的数据能校准。所以非技术岗位的新加坡估算目前**没有依据**，不建议显示。\n")

    # ---------------------------------------------------------------- 6 coverage
    w("## 6. 新加坡在招职位能估多少\n")
    w(f"新加坡在招职位 {E['n_sg_open']} 个，去掉实习和合同工 {E['n_interns']} 个，再去掉已写薪资的 {E['stated']} 个，剩 {E['n_todo']} 个需要估算。"
      "下面的结果是用线上那套估算代码（`jobtracker/salary/estimate.py`）逐个跑出来的：\n")
    rows = [[kk, v, p0(v / E["n_todo"])] for kk, v in E["outcome"].items()]
    w(table(["结果", "职位数", "占比"], rows))
    w("")
    w(f"前五行是能给出的估算，合计 {E['n_grounded']} 个，占技术类岗位（{E['n_in_scope']} 个）的 {p0(E['n_grounded'] / max(E['n_in_scope'], 1))}。\n")
    lmth = E["level_method"]
    tot = max(sum(lmth.values()), 1)
    w("技术类职位的职级来源：标题里的职级词 {}，只有要求年限 {}，两样都没有 {}。\n".format(
        p0((lmth.get("title", 0) + lmth.get("title+years", 0)) / tot), p0(lmth.get("years", 0) / tot),
        p0((lmth.get("none", 0) + lmth.get("ai-level", 0)) / tot)))
    w("在招职位最多的 25 家公司：\n")
    rows = []
    for c, v in sorted(E["by_company"].items(), key=lambda kv: -kv[1]["n"])[:25]:
        scoped = {kk: n for kk, n in v["outcome"].items() if kk != OUT_OF_SCOPE}
        main = max(scoped.items(), key=lambda kv: kv[1])[0] if scoped else "—"
        rows.append([nm(c), v["n"], v["in_scope"], v["grounded"], p0(v["grounded"] / v["in_scope"]) if v["in_scope"] else "—", v["no_level"], main])
    w(table(["公司", "需估算的职位", "其中技术类", "能估", "占技术类", "看不出职级", "技术类里最主要的情况"], rows, "lrrrrrl"))
    w("")
    w("按岗位大类（估算范围内的）：\n")
    rows = [[fam(f_), v["n"], v["grounded"], p0(v["grounded"] / v["n"])]
            for f_, v in sorted(E["by_family"].items(), key=lambda kv: -kv[1]["n"]) if v["grounded"] or f_ in T.ESTIMATE_FAMILIES or f_ == "software-engineering-manager"]
    w(table(["岗位大类", "需估算的职位", "能估", "占比"], rows))
    w("")

    # ---------------------------------------------------------------- 7 SG check
    w("## 7. 新加坡端到端检验\n")
    w(f"库里以新币写明薪资的新加坡职位有 {F['n']} 个。把薪资藏起来，用上面的方法估，再和雇主写的区间比。能估的 {F['n_estimated']} 个：\n")
    rows = [["合计", F["all"]["n"], bias(F["all"]["bias"]), p0(F["all"]["mae"]), p0(F["all"]["inside"]), p0(F["all"]["inside15"]), p0(F["all"]["overlap"])]]
    for t in ("1", "2a", "2b", "3", "4"):
        if t in F["by_tier"]:
            v = F["by_tier"][t]
            rows.append([T_NAME[t], v["n"], bias(v["bias"]), p0(v["mae"]), p0(v["inside"]), p0(v["inside15"]), p0(v["overlap"])])
    w(table(["估算依据", "职位数", "中点相对雇主区间中点", "平均误差", "中点落在雇主区间内", "落在区间外扩 15% 内", "显示的估算区间与雇主区间有重叠"], rows))
    w("")
    wn = F.get("why_not") or {}
    if wn:
        zh = {"out-of-scope": "不在估算范围", "no-level": "看不出职级", "out-of-range": "职级超出数据范围", "no-data": "公司没有数据",
              "intern-contract": "实习或合同工", "not-sg": "不在新加坡"}
        w("没估的 {} 个：{}。\n".format(F["n"] - F["n_estimated"], "，".join(f"{zh.get(kk, kk)} {v}" for kk, v in wn.items())))
    w("AMD 以外的逐条结果（金额为新元/年）：\n")
    rows = []
    for r in F["rows"]:
        if r["company"] == "amd":
            continue
        pred = r.get("pred")
        ok = pred is not None and not (isinstance(pred, float) and math.isnan(pred))
        verdict = "" if not ok else ("在区间内" if r.get("inside") else ("区间外 15% 以内" if r.get("inside15") else "偏离超过 15%"))
        rows.append([nm(r["company"]), r["title"][:48], f"{k(r['lo'])}–{k(r['hi'])}", k(pred) if ok else "估不了",
                     T_SHORT.get(r.get("tier"), "—") if ok else "—", verdict])
    w(table(["公司", "职位", "雇主区间", "估算", "依据", "结果"], rows, "lllrll"))
    w("")
    amd = F["by_company"].get("amd")
    if amd:
        w(f"AMD：{amd['n']} 个能估，{p0(amd['inside'])} 落在区间内，平均误差 {p0(amd['mae'])}。\n")
    w("要注意：\n")
    w("- **样本偏。** 绝大多数是 AMD 的硬件岗位，AMD 的职级名称（Senior、Staff、Principal）写得很清楚。标题不写职级的公司，结果不会这么好。\n")
    aw = F["by_company"].get("airwallex")
    if aw and aw["bias"] < -0.1:
        w(f"- **Airwallex 被低估了约 {p0(1 - math.exp(aw['bias']))}。** 它没有 Levels 数据，用的是美国招聘贴曲线乘“美国高薪成长公司”的系数。"
          "但 Airwallex 的根在亚太，新加坡的薪资相对美国明显更高。这正是缺少“公司自己的系数”时会出的问题："
          "以后它在新加坡写明薪资的职位多了，可以直接从招聘贴算出它自己的系数。\n")

    # ---------------------------------------------------------------- 8 error budget
    w("## 8. 各档估算大概能准到什么程度\n")
    t1 = F["by_tier"].get("1", {})
    rows = [
        [T_NAME["1"], f"美国同口径检验：平均误差 {p0(named['mae'])}，{p0(named['inside'])} 在雇主区间内；新加坡检验 {t1.get('n', 0)} 条：平均误差 {p0(t1.get('mae'))}", "±10% 左右"],
        [T_NAME["2a"], f"系数的留出检验：平均误差 {p0(comp['family']['mae'])}，{p0(comp['family']['within20'])} 在 ±20% 内", "±15% 左右"],
        [T_NAME["2b"], f"系数的留出检验（整家公司）：平均误差 {p0(grp['company']['mae'])}，{p0(grp['company']['within20'])} 在 ±20% 内", "±20% 左右"],
        [T_NAME["3"], f"美国招聘贴曲线的留出检验：平均误差 {p0(pc_['mae'])}；再乘系数（{p0(grp['company']['mae'])}）；新加坡检验里 Airwallex 偏低", "±25% 以上，可能有系统性偏差"],
        [T_NAME["4"], f"岗位系数的留出检验：平均误差 {p0(la['mae'])}，叠加在上面某一档之上", "±20% 左右"],
    ]
    w(table(["估算依据", "实测证据", "粗略判断"], rows, "lll"))
    w("")
    w("以上都还要再叠加职级判断的误差：标题写了职级的职位影响小；只有年限的，美国检验里平均误差从 "
      f"{p0(bm.get('title', {}).get('mae'))} 升到 {p0(bm.get('years', {}).get('mae'))}。\n")

    # ---------------------------------------------------------------- 9 limits
    w("## 9. 局限\n")
    other_share = E["by_family"].get("other", {}).get("n", 0) / E["n_todo"]
    w(f"1. **职级判断是最弱的一环。** 现在只用标题关键词和要求年限。新加坡需估算的职位里 {p0(E['no_level_share'])} 两样都没有"
      f"（最多的是 {'、'.join(nm(c) for c in E['no_level_top'])}）。要改善，得让 AI 审核直接输出标准职级和岗位大类。\n"
      "2. **Levels 的汇总数据不给样本数。** 有些格子可能只有两三个人提交，无法按样本量加权，只能每家公司算一票。"
      f"{A['n_ladders']} 条美国阶梯里有 {A['pooled_ladders']} 条出现过“高一级反而薪资更低”，已做单调化处理。\n"
      "3. **新加坡数据被 Levels 换成了美元**，换算汇率未知。本报告统一按 1.28 换回新元，可能有 1–2% 的出入。\n"
      f"4. **新加坡的检验样本太少、太偏。** {F['n']} 条里 {F['by_company_n'].get('amd', 0)} 条是 AMD。结论 4 只能算初步。\n"
      "5. **非技术岗位在新加坡没有数据。** 美国招聘贴能给出美国的岗位系数，但新加坡/美国的比例对这些岗位没有任何校准数据。\n"
      "6. **本土公司和银行没有数据。** Sea（除 Shopee 工程岗外）、OCBC、UOB、Razer 等在美国没有业务，“美国 × 系数”天然用不上。\n"
      f"7. **岗位大类是标题关键词临时分的**，{p0(other_share)} 的职位落在“其他”，另有一些分错。它只用于本报告的统计，不应直接展示给用户。\n"
      "8. **公司类型是人工归类的**，而且有的类型只有一两家公司。\n"
      "9. **对 Levels 的依赖。** 第一、二档完全靠 Levels 的数据。它的使用条款对这种用法有限制，哪天不能用了，这两档就没有了。\n")

    # ---------------------------------------------------------------- 10 next
    w("## 10. 现状和后续\n")
    w("1. **技术类岗位的估算已经做成线上代码**：`jobtracker/salary/estimate.py` 读 `jobtracker/salary/model.json`（由 `training.salary.export_model` 从本报告的同一份数据导出）。"
      "第 6、7 节就是用这套代码跑的。第 ①、② 档直接显示；第 ③、④ 档显示时注明“仅供参考”。\n"
      "2. **AI 审核新增三个字段**（岗位大类、路线、标准职级），用来替代本报告里的标题关键词规则。估算优先用 AI 的判断，没有时才退回规则。\n"
      "3. **销售类和非技术岗位暂不估。** 要做，先得有新加坡本地的数据（比如 MyCareersFuture，用之前要查 robots 和条款），本土公司和银行也靠它。\n"
      "4. **从招聘贴学公司自己的系数**：同一家公司在新加坡和美国都写了薪资的职位，可以直接算它的新美比例（Airwallex、OpenAI 已有几条）。\n")

    # ---------------------------------------------------------------- appendix
    w("## 附：文件和重跑方式\n")
    w("代码在 `training/salary/`（离线分析，不部署）：\n")
    w("- `taxonomy.py`：岗位大类、标准职级、标题规则、公司类型、汇率；\n"
      "- `levelmap.py`：公司职级 → 标准职级；\n"
      "- `build_samples.py`：生成 `salary.db`（样本表、职级对照表、在招职位的定位）；\n"
      "- `diagnose.py`、`report.py`：本报告和系数文件；`export_model.py`：导出线上用的模型文件；`level_check.py`：用美国带薪资的职位检验职级判断。\n")
    w("输出在 `~/review-lab/salary/out/`：`salary.db`、`salary_coefficients.json`、`level_map.csv`、`sg_us_pairs.csv`、"
      "`us_validation.csv`、`sg_check.csv`、`coverage_sg.csv`。线上用的模型文件是 `jobtracker/salary/model.json`。\n")
    w("重跑（在 WSL 里，用带 numpy/pandas 的那个 Python；输入是两份只读副本，不碰线上）：\n")
    w("```\ncd /mnt/c/Users/Administrator/job-tracker\nPY=~/sft/.venv/bin/python\nD=/mnt/c/Users/Administrator/review-lab/salary\n"
      "$PY -m training.salary.build_samples --jobs $D/jobs-snap.db --levels $D/levels.db --out $D/out\n"
      "$PY -m training.salary.diagnose --db $D/out/salary.db --out $D/out --report docs/salary-diagnostics.md\n```\n")
    return "\n".join(o)


T_NAME = {"1": "① 同公司同岗位，Levels 有新加坡数据",
          "2a": "②a 同公司同岗位美国数据 × 这家公司自己的新美系数",
          "2b": "②b 同公司同岗位美国数据 × 同类公司的新美系数",
          "3": "③ 这家公司美国招聘贴的薪资曲线 × 新美系数",
          "4": "④ 同公司软件工程岗位的数据 × 岗位系数"}
OUT_OF_SCOPE = "不在估算范围：销售类和非技术岗位"
NO_LEVEL = "技术类，但职位看不出职级"
OUT_OF_RANGE = "技术类，但职级超出这家公司已有数据的范围"
NO_DATA = "技术类，但没有这家公司的任何薪资数据"
T_NAME["5"] = "⑤ 联网检索整理的这家公司新加坡薪资表（jobtracker/salary/web.json）"
T_ORDER = [T_NAME[k_] for k_ in ("1", "2a", "2b", "3", "4", "5")] + [OUT_OF_SCOPE, NO_LEVEL, OUT_OF_RANGE, NO_DATA]
T_SHORT = {"1": "① 新加坡数据", "2a": "②a 美国 × 公司系数", "2b": "②b 美国 × 同类系数", "3": "③ 美国招聘贴 × 系数", "4": "④ 其他岗位 × 岗位系数"}
