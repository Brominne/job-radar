"""Vocabulary of the salary estimate: job families, the standard level scale, company groups,
and the title rules that place a posting on both when the AI review has not said (or not yet).

Standard library only: this module runs on the servers. The AI review fields job_family / track /
std_level use AI_FAMILIES, TRACKS and STD_LEVELS from here.
"""
from __future__ import annotations

import re

# USD -> SGD. 12-month mean to 2026-12-03 (ECB reference rates via frankfurter.app: mean 1.2806,
# range 1.2617-1.2982, spot 1.2937). Levels.fyi reports Singapore pay in USD; postings state SGD.
FX_USD_SGD = 1.28

# ---------------------------------------------------------------------------------------------
# Job families. The first ten are Levels.fyi's slugs (the families pulled into levels.db);
# the rest exist only on postings.
LEVELS_FAMILIES = (
    "software-engineer", "software-engineering-manager", "product-manager", "data-scientist",
    "product-designer", "technical-program-manager", "solution-architect", "sales",
    "hardware-engineer", "data-analyst",
)
EXTRA_FAMILIES = (
    "trading-investment", "customer-success", "support", "people", "legal", "compliance-risk",
    "policy-trust-safety", "finance", "marketing", "operations", "it", "admin", "other",
)
FAMILIES = LEVELS_FAMILIES + EXTRA_FAMILIES

FAMILY_ZH = {
    "software-engineer": "软件工程", "software-engineering-manager": "工程经理", "product-manager": "产品经理",
    "data-scientist": "数据科学/研究", "product-designer": "设计", "technical-program-manager": "技术项目经理",
    "solution-architect": "解决方案/售前", "sales": "销售", "hardware-engineer": "硬件/制造工程",
    "data-analyst": "数据分析", "trading-investment": "交易/投资", "customer-success": "客户成功", "support": "客服/支持",
    "people": "人力/招聘", "legal": "法务", "compliance-risk": "合规/风控", "policy-trust-safety": "政策/信任与安全",
    "finance": "财务", "marketing": "市场", "operations": "运营/战略", "it": "IT/信息安全运营",
    "admin": "行政", "other": "其他",
}

# ---- what the AI review outputs -----------------------------------------------------------------
# job_family: one of AI_FAMILIES. A people manager belongs to the family of the team they manage
# (an Engineering Manager is software-engineer + track management), so "software-engineering-manager"
# is not a label; pay_family() derives it for the Levels.fyi lookup.
AI_FAMILIES = tuple(f for f in FAMILIES if f != "software-engineering-manager")
TRACKS = ("ic", "management")
FAMILY_DEFS = {
    "software-engineer": "builds or runs software and systems: backend, frontend, mobile, infrastructure, SRE/DevOps, "
                         "security engineering, data engineering, ML engineering, QA/test automation, embedded software, research engineer",
    "hardware-engineer": "designs, verifies, tests or manufactures chips and physical products: IC/ASIC design and verification, "
                         "electrical/mechanical/RF, process, equipment, yield, test, manufacturing and quality engineering, technicians",
    "data-scientist": "data science, applied or research scientist, ML/AI research, statistics, economists",
    "data-analyst": "analytics, BI and reporting roles whose main work is analysing data",
    "product-manager": "owns what a product should do: product manager, product owner, product lead (not product marketing, "
                       "not program or project management)",
    "product-designer": "UX/UI, product, visual, interaction and game design, UX research, art",
    "technical-program-manager": "runs engineering programmes and technology projects: TPM, engineering programme/delivery/"
                                 "release manager, IT business or systems analyst who specifies and coordinates technology projects",
    "solution-architect": "customer-facing technical roles: solutions architect/engineer, sales engineer, pre-sales, forward-deployed "
                          "engineer, implementation consultant, technical account manager, professional services",
    "sales": "sells or owns revenue relationships: account executive, account manager, business development, partnerships, "
             "relationship manager, private banking and wealth advisers",
    "customer-success": "post-sales relationship and adoption: customer success manager, onboarding, renewals",
    "support": "customer or technical support, customer service, complaints handling, contact centre",
    "marketing": "marketing, brand, communications and PR, content, social media, events, community, growth marketing, developer relations",
    "operations": "business operations, strategy, non-engineering programme or project management, supply chain, logistics, "
                  "procurement, planning, process and vendor management, general management",
    "finance": "accounting, financial planning and analysis, tax, corporate treasury, payroll, investor relations, corporate development",
    "legal": "counsel, legal operations, paralegal, company secretary",
    "compliance-risk": "compliance, AML/KYC and financial crime, credit, market and operational risk, internal audit, fraud, regulatory affairs",
    "policy-trust-safety": "trust and safety, content moderation, platform policy and enforcement, public policy and government affairs",
    "people": "human resources, recruiting, compensation and benefits, learning and development, employee relations",
    "trading-investment": "quantitative research, trading, portfolio management, investment analysis, markets dealing and structuring",
    "it": "internal IT and information security operations: helpdesk, systems and network administration, IT service management, "
          "security analyst, governance-risk-compliance for IT (security ENGINEERS are software-engineer)",
    "admin": "executive and administrative assistants, office and workplace management, facilities, reception, travel",
    "other": "anything else, including general talent-pool postings",
}
assert set(FAMILY_DEFS) == set(AI_FAMILIES)

# Families the estimate covers: fixed-pay technical and product roles with Levels.fyi data on both sides.
# Sales-type roles (sales, pre-sales, customer success: posted bands are on-target earnings) and
# non-technical roles (no Singapore data to calibrate against) are left out on purpose.
ESTIMATE_FAMILIES = ("software-engineer", "hardware-engineer", "data-scientist", "product-manager",
                     "product-designer", "technical-program-manager")
MANAGED_ENGINEERING = ("software-engineer", "hardware-engineer", "data-scientist")


def pay_family(family: str, track: str | None) -> str:
    """The Levels.fyi family whose ladder prices this (family, track): engineering people managers
    have their own ladder there."""
    if track in ("management", "mgmt") and family in MANAGED_ENGINEERING:
        return "software-engineering-manager"
    return family


# ---------------------------------------------------------------------------------------------
# Standard level scale. Levels 1-7 follow the IC ladder; management titles sit on the same scale
# by pay-equivalence (first-line manager ~ 4) and run on to 9.
# yoe = typical total years of experience (Levels.fyi's own ranges for its L1-L6, stretched to 7 steps).
STD_LEVELS = {
    0: ("Intern", "实习", None),
    1: ("Entry", "入门", (0, 2)),
    2: ("Mid", "中级", (2, 5)),
    3: ("Senior", "高级", (5, 8)),
    4: ("Staff / Manager", "Staff / 一线经理", (8, 12)),
    5: ("Senior Staff / Senior Manager", "Senior Staff / 高级经理", (10, 15)),
    6: ("Principal / Director", "Principal / 总监", (12, None)),
    7: ("Distinguished / Senior Director", "Distinguished / 高级总监", (15, None)),
    8: ("VP", "副总裁", None),
    9: ("SVP+", "高级副总裁及以上", None),
}


def level_from_years(years: float | None) -> float | None:
    """Standard level from the minimum years a posting requires.

    Calibrated on US postings whose pay band could be matched to the company's Levels.fyi ladder
    (docs/salary-diagnostics.md, section 2): up to 5 required years each year is worth about 0.44
    of a level; beyond that employers ask for more years without paying a higher level (about
    0.13 of a level per extra year), so "8+ years" is a strong Senior, not a Staff.
    """
    if years is None:
        return None
    y = max(0.0, float(years))
    s = 1.0 + 0.44 * y if y <= 5 else 3.2 + 0.13 * (y - 5)
    return round(min(s, 5.0), 2)


# The AI review's 5-step level is decided by the same years (0-2 early, 3-7 mid, 8-12 advanced, 13+ director).
AI_LEVEL_TO_STD = {0: 0.0, 1: 1.4, 2: 2.9, 3: 3.8, 4: 5.0}

# ---------------------------------------------------------------------------------------------
# Title -> family. Ordered; the first rule that matches wins. A rule with cond 'semi' only applies to
# semiconductor / hardware companies (there a plain "Product Engineer" is a hardware job).
_F = re.I
_HW_STRICT = (
    r"\b(hardware|asic|fpga|rtl|silicon|soc|vlsi|analog|mixed[- ]signal|serdes|dft|physical design|ic design|"
    r"circuit|pcb|pcba|board|signal integrity|power integrity|signal & power|design verification|"
    r"electrical|mechanical|optical|photonics|rf|packaging|ate|slt|wafer|lithography|etch|"
    r"thin films?|metrology|yield|failure analysis|mechatronics|robotics hardware|thermal|"
    r"manufacturing|equipment|process integration|device|nand|dram|layout|eda) "
    r"(engineer|engineering|technician|designer|architect|technologist)\b|"
    r"\b(silicon|ic|chip|soc|asic|analog|digital|physical|memory|circuit|pcb|hardware) design\b|"
    r"\btechnician\b|\bphysical (design|integration)\b|\bsmts\b|\bpmts\b|\bdata ?cent(er|re) (technician|engineer)")
# "Product Manager, Data Engineering" / "Project Manager, Engineering Infra" manage a product or a project, not engineers
_NOT_COMPOUND = "".join(f"(?<!{w} )" for w in ("product", "project", "program", "programme", "category", "account"))
_RULES: list[tuple[str, str, str | None]] = [
    ("admin", r"\b(executive|administrative|personal|team) assistant\b|\breceptionist\b|\bsecretary\b", None),
    ("software-engineering-manager",
     r"\bengineering (manager|director)\b|\b" + _NOT_COMPOUND + r"(manager|director|head|vp|vice president),? (of )?"
     r"(software |data |platform |infrastructure |security |machine learning |ml |ai |site reliability |quality |hardware )?"
     r"(engineering|development)\b(?! operations| program| excellence)|\bhead of engineering\b|"
     r"\bsoftware development manager\b|\bsdm\b|\b" + _NOT_COMPOUND + r"manager,? software\b|"
     r"\b(sre|devops|qa|software|data engineering|ml|machine learning) manager\b", None),
    ("technical-program-manager", r"\btechnical (program|programme|project) manager\b|\btpm\b", None),
    ("marketing", r"\bmarketing\b|\bpmm\b", None),
    ("legal", r"\bcounsel\b|\battorney\b|\bparalegal\b|\blawyer\b", None),
    ("people", r"\brecruit|\btalent acquisition\b|\bsourcer\b|\bhrbp\b|\bhuman resources?\b|(?-i:\bHR\b)", None),
    ("product-designer",
     r"\b(product|ux|ui|ux/ui|ui/ux|visual|interaction|brand|graphic|motion|content|experience|service|web|"
     r"game|communication|digital) design(er)?\b|\bux (researcher|writer)\b|\buser (experience )?research(er)?\b|"
     r"\bdesign (lead|manager|director|program|operations|researcher|technologist)\b|\bhead of design\b|"
     r"\b(art|creative) director\b|\b(2d|3d|concept|technical|ui|vfx) artist\b|\banimator\b|\billustrator\b", None),
    ("product-manager",
     r"\bproduct (manager|management|owner|lead|strategist)\b|\bgroup product\b|\bhead of product\b|\bproduct director\b|"
     r"\b(director|vp|vice president|head),? (of )?product( management)?\s*($|[,(/|-])|"
     r"^(vice president|vp|director|head)\s*[-,]\s*product\b", None),
    ("solution-architect",
     r"\bsolutions? (architect|architecture|engineer|engineering|consultant|specialist)\b|\bsales engineer|\bpre-?sales\b|"
     r"\bcustomer (engineer|architect)\b|\bforward deployed\b|\bfield (engineer|cto)\b|"
     r"\btechnical (account manager|solutions|consultant|architect|specialist|advisor)\b|"
     r"\bimplementation (engineer|consultant|specialist|manager)\b|\bprofessional services\b|"
     r"\bdeployment (engineer|strategist)\b|\bapplied ai (engineer|architect|delivery)\b|\bpartner (solutions|engineer)\b|"
     r"\bdelivery (lead|manager|architect|consultant)\b|\bresident (engineer|architect)\b|\bsolutions lead\b", None),
    ("support", r"\bsupport (engineer|engineering)\b", None),
    ("it", r"(?-i:\bIT\b) (support|operations|manager|specialist|engineer|analyst|lead|director|administrator|"
                    r"technician|service|infrastructure|asset)|\bsystems? administrator\b|\bsysadmin\b|\bhelp ?desk\b|"
                    r"\bservice desk\b|\bav (engineer|technician)\b", None),
    ("operations", r"\bcategory manager\b|\b(procurement|sourcing) (manager|specialist|lead|analyst|director)\b", None),   # buyers of software / hardware
    ("hardware-engineer", _HW_STRICT, None),
    ("hardware-engineer",
     r"\bengineer(ing)?\b|\bmember of technical staff\b|\bmts\b|\barchitect\b|\bdesigner\b|\btechnologist\b", "semi"),
    ("software-engineer",
     r"\bsoftware\b|\bsde\b|\bswe\b|(?-i:\bSW\b)|\bsite reliability\b|\bsre\b|\bdevops\b|\bfull[- ]?stack\b|\bback[- ]?end\b|"
     r"\bfront[- ]?end\b|\bios\b|\bandroid\b|\bweb developer\b|\bmember of technical staff\b|\bmts\b|\bsdet\b|"
     r"\bprogrammer\b|\balgo(rithm)? developer\b|\bengineer\b|\barchitect\b|"
     r"\bdeveloper\b(?! (relations|advocate|advocacy|experience|marketing|education|community|support|success|"
     r"partnerships?|programs?))", None),
    ("data-scientist",
     r"\bdata scien|\bscientist\b|\bresearcher\b(?=.*\b(ai|ml|machine learning|deep learning|nlp|llm|alignment|"
     r"interpretability|safety)\b)|\b(ai|ml|machine learning|alignment|interpretability) research(er)?\b|"
     r"\beconomist\b|\bstatistician\b", None),
    ("trading-investment",
     r"\bquant|\btrader\b|\btrading\b(?! (systems?|infrastructure|platform|applications?|technology|support|operations|"
     r"compliance|surveillance))|\bportfolio manager\b|\bmarket mak|\bfundamental analyst\b|"
     r"\binvestment (analyst|associate|professional)\b|\bglobal markets\b|\bdealer\b", None),
    ("data-analyst",
     r"\b(data|business|bi|business intelligence|product|analytics|insights|reporting|growth|web|"
     r"operations|strategy) analyst\b|\banalytics\b|\bbusiness intelligence\b|\bdata (analysis|visuali[sz]ation|steward|"
     r"governance|management|specialist|operations)\b", None),
    ("operations",
     r"\b(sales|revenue|gtm|go[- ]to[- ]market|business|deal|field|partner|people|product|customer|"
     r"support|legal|finance|trading|market|payment|payments|risk|platform|data ?center|site|workplace|"
     r"engineering|research|strategy|program|studio|creator|content|community|merchant|seller|"
     r"logistics|fulfil+ment|supply chain|compute|capacity) (operations|ops|strategy|planning|enablement|excellence)\b|"
     r"\bstrategy (&|and) operations\b|\bbiz ?ops\b|\bchief of staff\b|\bdeal desk\b", None),
    ("customer-success",
     r"\bcustomer success\b|\bcsm\b|\bclient success\b|\bcustomer experience\b|\baccount management\b|"
     r"\bonboarding (manager|specialist|lead)\b|\brenewals?\b|\bcustomer (outcomes|adoption|value)\b", None),
    ("support",
     r"\b(customer|technical|product|client|user|member|trade|trading|application|production|desktop|"
     r"developer|merchant|seller|premium) support\b|\bsupport (specialist|analyst|agent|associate|"
     r"lead|manager|advocate|operations)\b|\bcustomer (service|care|advocate)\b|\bcomplaints\b|"
     r"\binbound specialist\b|\bcall cent(er|re)\b", None),
    ("sales",
     r"\baccounts? (executive|manager|director)\b|\bsales\b|\bbusiness development\b|\bbdr\b|\bsdr\b|"
     r"\bpartnerships?\b|\bpartner (manager|development|sales|lead|director)\b|\bchannel\b|\balliances\b|"
     r"\bgo[- ]to[- ]market\b|\bgtm\b|\bclient (partner|executive|director|solutions|advisor)\b|"
     r"\brelationship manager\b|\bcommercial (lead|manager|director)\b|\bmerchant (acquisition|growth)\b|"
     r"\binstitutional (sales|coverage)\b|\bwealth\b|\bprivate bank|\bbanker\b|\bteller\b|\bbancassurance\b|"
     r"\bkey accounts?\b|\baccount strategist\b|\bbrand partner|\bstrategic accounts\b|\badvisor\b|\bpremier\b|"
     r"\bdistrict manager\b|\baccount representative\b|\bpartner ecosystem\b|\bdeal strategist\b|\bmortgage\b", None),
    ("people",
     r"\btalent\b|\bpeople\b|\bcompensation\b|\bbenefits\b|\btotal rewards\b|\blearning (&|and) development\b|\bl&d\b|"
     r"\bemployee (relations|experience|mobility)\b|\bpayroll\b|\bworkforce\b|\bdei\b|\borgani[sz]ational development\b", None),
    ("legal", r"\blegal\b|\blitigation\b|\bcontracts? (manager|specialist|administrator|negotiator)\b|\bcompany secretar", None),
    ("policy-trust-safety",
     r"\btrust (&|and) safety\b|\bcontent moderat|\bmoderator\b|\bpolicy (enforcement|specialist|analyst|manager|lead)\b|"
     r"\bcontent (quality|review|policy|integrity)\b|\bintegrity\b|\bsafety (specialist|analyst|operations)\b|"
     r"\bquality (analyst|assurance specialist|rater)\b|\bpublic policy\b|\bgovernment (relations|affairs)\b", None),
    ("compliance-risk",
     r"\bcompliance\b|\baml\b|\bkyc\b|\bkyb\b|\bfinancial crime|\bfincrime\b|\bsanctions\b|\brisk\b|\baudit|\bfraud\b|"
     r"\binvestigat|\bregulatory\b|\bgovernance\b|\bmlro\b|\bsurveillance\b|\bcredit (analyst|officer|approver|underwrit)|"
     r"\bunderwrit|\bcontrols? (officer|testing|assurance|manager)\b|\bmonitoring (&|and) testing\b", None),
    ("finance",
     r"\baccount(ant|ing)\b|\bfinance\b|\bfinancial (analyst|planning|reporting|controller|operations|accountant)\b|"
     r"\bfp&a\b|\btax\b|\btreasury\b|\bcontroller\b|\bbilling\b|\bcollections\b|\binvestor relations\b|"
     r"\bcorporate development\b|\bm&a\b|\bbookkeep|\baccounts (payable|receivable)\b|\brevenue (accountant|accounting|"
     r"recognition)\b|\bcosting\b|\bactuar|\bfund (accountant|administration)\b|\bsettlements?\b|\breconciliation\b|"
     r"\bpricing\b", None),
    ("marketing",
     r"\bbrand\b|\bcommunications?\b|\bcomms\b|\bcopywriter\b|\bsocial media\b|\bpublic relations\b|"
     r"\bevents?\b|\bcommunity\b|\bseo\b|\bcampaign|\bcreative\b|\beditor(ial)?\b|\bdeveloper (relations|advocate|advocacy)\b|"
     r"\bevangelist\b|\binfluencer\b|\bcreator\b|\bcontent (strategist|writer|lead|manager|specialist|creator)\b|"
     r"\bgrowth\b|\buser acquisition\b|\blocali[sz]ation\b|\btranslator\b|\btechnical writer\b|(?-i:\bPR\b)|\bmedia\b|"
     r"\bpublic affairs\b", None),
    ("it",
     r"\bnetwork (administrator|specialist|analyst)\b|\bend[- ]user\b|\bworkplace technology\b|"
     r"\binformation technology\b|\binformation security\b|\bcyber|"
     r"\bsecurity (analyst|manager|operations|specialist|officer|lead|director|consultant|governance|grc|program)\b|"
     r"\bgrc\b|\bsoc analyst\b", None),
    ("admin",
     r"\badministrative\b|\badministrator\b|\badmin\b|\boffice (manager|coordinator|assistant)\b|"
     r"\bworkplace\b|\bfacilities\b|\btravel\b|\breal estate\b|\bfront desk\b|\bchef\b|\bculinary\b|"
     r"\bsecurity (guard|officer)\b|\bphysical security\b", None),
    ("operations",
     r"\boperations?\b|\bops\b|\bstrategy\b|\bstrategic\b|\bprograms?\b|\bprogramme\b|"
     r"\bproject (manager|management|coordinator|lead)\b|\bsupply\b|\blogistics\b|\bprocurement\b|\bsourcing\b|"
     r"\bplanning\b|\bplanner\b|\bbusiness (manager|partner|analyst|lead|management)\b|\bpmo\b|\bvendor\b|\bfulfil|"
     r"\bwarehouse\b|\benablement\b|\bprocess (improvement|excellence)\b|\bbuyer\b|\bcategory manager\b|\binventory\b|"
     r"\bproduction control\b|\bmaterials\b|\bconsultant\b|\bspecialist\b|\bcoordinator\b|\bgeneral manager\b|"
     r"\bcountry manager\b|\bfounder|\bentrepreneur|\banalyst\b|\bintelligence\b", None),
    ("software-engineer",
     r"\bengineering\b|\btechnical staff\b|\bmachine learning\b|\bml\b|\bai\b|\binfrastructure\b|"
     r"\bplatform\b|\bcloud\b|\bqa\b|\b(tech|technical) lead\b|\bsecurity\b|\bdata\b|\bresearch(er)?\b|\btechnolog", None),
]
_FAMILY_RULES = [(f, re.compile(p, _F), cond) for f, p, cond in _RULES]

ENGINEERING_FAMILIES = {"software-engineer", "software-engineering-manager", "hardware-engineer", "data-scientist",
                        "technical-program-manager", "solution-architect", "product-manager", "product-designer",
                        "data-analyst", "trading-investment"}


def _norm(title: str) -> str:
    return " ".join((title or "").replace("\u2013", "-").replace("\u2014", "-").replace("\uff0c", ",").split())


def family_of(title: str, group: str | None = None) -> str:
    t = _norm(title)
    for fam, pat, cond in _FAMILY_RULES:
        if cond and cond != group:
            continue
        if pat.search(t):
            return fam
    return "other"


# ---------------------------------------------------------------------------------------------
# Title -> seniority hint (standard level) and track.
_INTERN = re.compile(r"\bintern(ship)?s?\b|\bco-?op\b|\bapprentice|\bworking student\b|\bsummer analyst\b|\btrainee\b", _F)
_NEWGRAD = re.compile(r"\bnew grad|\bgraduate\b|\buniversity grad|\bearly[- ]career\b|\bentry[- ]level\b|\bcampus\b|"
                      r"\b20\d\d (grad|start|phd)|\bfresh grad|\bgraduate program", _F)
# People managers: the title starts with the rank ("Senior Manager, X", "Director of X", "Head of X"),
# or names an engineering manager. "Product Manager, X" / "Customer Success Manager" are IC titles.
_PEOPLE_MGR = re.compile(
    r"^(senior |sr\.? |associate |assistant |group |regional |global |deputy |executive )*"
    r"(manager|director|head|vp|vice president|svp|avp)\b|\bengineering (manager|director)\b|\bhead of\b|"
    r"\bmanager of\b|\b(people|team) manager\b", _F)
_SLASH = re.compile(r"\b(junior|mid|senior|sr\.?|lead|staff|principal)\s*(?:/|\bor\b|&)\s*(junior|mid|senior|sr\.?|lead|staff|principal)\b", _F)
_SLASH_LV = {"junior": 1.0, "mid": 2.0, "senior": 3.0, "sr": 3.0, "sr.": 3.0, "lead": 4.0, "staff": 4.0, "principal": 6.0}

_SENIORITY: list[tuple[re.Pattern, float, str]] = [(re.compile(p, _F), lv, kind) for p, lv, kind in [
    (r"\b(svp|senior vice president|evp|executive vice president)\b|\bchief [a-z ]+ officer\b|^(cto|ceo|cfo|coo|ciso)\b", 8.5, "exec"),
    (r"\b(vp|vice president)\b", 8.0, "exec"),
    (r"\b(senior|sr\.?) director\b", 7.0, "director"),
    (r"\b(global |regional )?head\b", 6.5, "director"),
    (r"\b(associate|assistant) director\b", 5.5, "director"),
    (r"\bdirector\b", 6.0, "director"),
    (r"\b(distinguished|fellow)\b", 7.0, "ic"),
    (r"\b(senior|sr\.?) principal\b", 6.5, "ic"),
    (r"\bprincipal\b", 6.0, "ic"),
    (r"\b(senior|sr\.?) staff\b", 5.0, "ic"),
    (r"\bstaff\s?\+", 4.5, "ic"),
    (r"\bstaff\b(?! accountant| attorney| counsel)", 4.0, "ic"),
    (r"\b(senior|sr\.?) manager\b", 5.0, "manager"),
    (r"\b(senior|sr\.?) (engineering |product |program |project )?lead\b", 4.5, "ic"),
    (r"\b(senior|sr\.?)\s?\+", 3.5, "ic"),
    (r"\b(senior|sr\.?) associate\b", 2.0, "ic"),
    (r"\b(senior|sr\.?) analyst\b", 2.5, "ic"),
    (r"\b(tech|technical|team|engineering) lead\b|\blead\b", 4.0, "lead"),
    (r"\b(senior|sr\.?)\b.*\b(ii|2)\b", 3.5, "ic"),
    (r"\b(senior|sr\.?)\b", 3.0, "ic"),
    (r"\b(iv|4)$|\b(iv|4)[,: -]", 3.3, "ic"),
    (r"\b(iii|3)$|\b(iii|3)[,: -]", 2.7, "ic"),
    (r"\b(ii|2)$|\b(ii|2)[,: -]", 2.0, "ic"),
    (r"\b(i|1)$|\b(i|1)[,: -]", 1.0, "ic"),
    (r"\b(junior|jr\.?)\b|^associate\b|\bassociate (software|data|product|engineer|consultant|analyst)\b", 1.0, "ic"),
    (r"\bassistant manager\b", 2.5, "ic"),
]]

# People-manager titles have their own ladder: "Senior Software Engineering Manager" is a senior manager (5), not a
# "senior" (3), and "Engineering Manager II" is not a level-2 engineer. Checked first when the title is a manager's.
_MGMT: list[tuple[re.Pattern, float]] = [(re.compile(p, _F), lv) for p, lv in [
    (r"\b(svp|senior vice president|evp|executive vice president)\b|\bchief [a-z ]+ officer\b|^(cto|ceo|cfo|coo|ciso)\b", 8.5),
    (r"\b(vp|vice president)\b", 8.0),
    (r"\b(senior|sr\.?) director\b", 7.0),
    (r"\b(global |regional )?head\b", 6.5),
    (r"\b(associate|assistant) director\b", 5.5),
    (r"\bdirector\b", 6.0),
    (r"\b(senior|sr\.?) principal\b", 6.5),                        # "Principal Engineering Manager": the rank word stands
    (r"\bprincipal\b", 6.0),
    (r"\b(senior|sr\.?)\b.*\bmanager\b|\bmanager\b.*\b(iii|3)\b", 5.0),
    (r"\bmanager\b.*\b(ii|2)\b", 4.5),
    (r"\b(associate|assistant) manager\b", 2.5),                    # a rank below manager, paid like an experienced IC
    (r"\bmanager\b|\b(team|tech|technical|engineering) lead\b", 4.0),
]]

# Corporate ranks at banks: "VP" is a mid-career rank there, not an executive.
_BANK_RANKS: list[tuple[re.Pattern, float]] = [(re.compile(p, _F), lv) for p, lv in [
    (r"\b(md|managing director)\b", 7.0),
    (r"\b(ed|executive director)\b", 6.0),
    (r"\b(svp|fvp)\d?\b|\b(senior|first) (vice president|vp)\b", 5.0),
    (r"\bavp\d?\b|\b(assistant|asst\.?) (vice president|vp)\b|\bassistant manager\b|(?-i:\bAM\b)", 3.0),
    (r"\bvp\d?\b|\bvice president\b", 4.0),
    (r"\b(senior|sr\.?) (officer|associate|executive|analyst)\b", 2.3),
    (r"\b(officer|associate|executive)\b", 1.5),
]]


def seniority_of(title: str, family: str | None = None, group: str | None = None) -> tuple[float | None, str, str]:
    """(standard-level hint or None, track 'ic'|'mgmt', which rule fired)."""
    t = _norm(title)
    fam = family or family_of(t, group)
    if _INTERN.search(t):
        return 0.0, "ic", "intern"
    track = "mgmt" if (fam == "software-engineering-manager" or _PEOPLE_MGR.search(t)) else "ic"
    if group == "bank":
        for pat, lv in _BANK_RANKS:
            if pat.search(t):
                return lv, ("mgmt" if lv >= 6 else "ic"), "bank-rank"
    if track == "mgmt" and not _NEWGRAD.search(t):
        for pat, lv in _MGMT:
            if pat.search(t):
                return lv, "mgmt", "manager"
    m = _SLASH.search(t)
    if m:
        a, b = (_SLASH_LV[x.lower().rstrip(".")] for x in m.groups())
        return round((a + b) / 2, 1), track, "ic"
    head = re.split(r"\s[-(]\s?|\s\(|,", t, maxsplit=1)[0] if track == "ic" else t   # "Senior X - Team (Y III)" -> head
    for scope in (head, t):
        for pat, lv, kind in _SENIORITY:
            if not pat.search(scope):
                continue
            if kind == "manager" and track == "ic":
                lv = 4.0                       # "... Senior Manager" inside an IC-style title
            if kind == "lead" and fam not in ENGINEERING_FAMILIES:
                lv = 3.5
            if kind in ("director", "exec"):
                track = "mgmt"
            return lv, track, kind
    if _NEWGRAD.search(t):
        return 1.0, track, "newgrad"
    if track == "mgmt":
        return 4.0, "mgmt", "manager"
    if re.search(r"\bmanager\b", t, _F):
        # "Customer Success Manager", "Finance Manager": an experienced IC title in most ladders
        return None, "ic", "ic-manager"
    return None, track, "none"


def posting_level(title: str, min_years, ai_level, family: str | None = None,
                  group: str | None = None) -> tuple[float | None, str, str]:
    """A-priori standard level of a posting: title word first, then required years, then the AI's 5-step level.
    Returns (level, track, method)."""
    hint, track, kind = seniority_of(title, family, group)
    y = level_from_years(min_years)
    if hint is not None:
        if y is not None and kind in ("ic", "lead") and hint >= 1.0 and abs(y - hint) >= 1.5:
            return round((2 * hint + y) / 3, 2), track, "title+years"      # title and years disagree: lean on title
        return hint, track, "title"
    if y is not None:
        return (max(y, 2.5) if kind == "ic-manager" else y), track, "years"
    if ai_level is not None and int(ai_level) in AI_LEVEL_TO_STD:
        return AI_LEVEL_TO_STD[int(ai_level)], track, "ai-level"
    return None, track, "none"


# ---------------------------------------------------------------------------------------------
# US metro of a posting (Levels.fyi has a separate Bay Area cut).
_BAY = re.compile(r"san francisco|\bsf\b|bay area|mountain view|menlo park|palo alto|san jose|sunnyvale|santa clara|"
                  r"cupertino|redwood city|san mateo|south san francisco|oakland|fremont|san bruno|foster city|"
                  r"los gatos|milpitas|pleasanton|dublin, ?ca|berkeley|emeryville", _F)
_NYC = re.compile(r"new york|\bnyc\b|brooklyn|manhattan|jersey city|stamford", _F)
_SEA = re.compile(r"seattle|bellevue|redmond|kirkland", _F)
_REMOTE = re.compile(r"remote|distributed|anywhere", _F)


def us_metro(labels: str) -> str:
    s = labels or ""
    if _BAY.search(s):
        return "bay-area"
    if _NYC.search(s):
        return "nyc"
    if _SEA.search(s):
        return "seattle"
    if _REMOTE.search(s):
        return "us-remote"
    return "us-other"


# ---------------------------------------------------------------------------------------------
# Company groups used for pooling (shrinkage target of a company with little data).
COMPANY_GROUP = {
    # US big tech / established tech
    "google": "us-tech", "meta": "us-tech", "microsoft": "us-tech", "airbnb": "us-tech", "palantir": "us-tech", "riotgames": "us-tech",
    "amazon": "us-tech", "salesforce": "us-tech", "adobe": "us-tech", "autodesk": "us-tech",
    "cisco": "us-tech", "paypal": "us-tech", "visa": "us-tech", "mastercard": "us-tech", "twilio": "us-tech",
    "zendesk": "us-tech", "unity": "us-tech", "okta": "us-tech", "hubspot": "us-tech", "mongodb": "us-tech",
    "crowdstrike": "us-tech", "hp": "us-tech", "hpe": "us-tech", "dell": "us-tech",
    # high-paying growth / AI companies
    "openai": "us-growth", "anthropic": "us-growth", "databricks": "us-growth", "snowflake": "us-growth",
    "stripe": "us-growth", "datadog": "us-growth", "cloudflare": "us-growth", "airwallex": "us-growth",
    "plaud": "us-growth", "zilliz": "us-growth", "manus": "us-growth",
    # semiconductors / hardware
    "nvidia": "semi", "amd": "semi", "micron": "semi", "qualcomm": "semi", "broadcom": "semi",
    # crypto
    "coinbase": "crypto", "binance": "crypto", "okx": "crypto", "cryptocom": "crypto", "gemini": "crypto",
    "ripple": "crypto", "circle": "crypto",
    # trading firms / hedge funds
    "hrt": "trading", "janestreet": "trading", "drw": "trading", "optiver": "trading", "squarepoint": "trading",
    "tower": "trading", "jump": "trading", "point72": "trading", "qrt": "trading", "millennium": "trading",
    "virtu": "trading", "worldquant": "trading", "schonfeld": "trading", "akuna": "trading", "xtx": "trading",
    # Chinese tech
    "tiktok": "cn-tech", "tencent": "cn-tech", "neteasegames": "cn-tech", "minimax": "cn-tech", "agibot": "cn-tech",
    "bambulab": "cn-tech", "insta360": "cn-tech", "papergames": "cn-tech", "ecoflow": "cn-tech", "moomoo": "cn-tech",
    "lalamove": "cn-tech", "patsnap": "cn-tech", "bytedance": "cn-tech", "hoyoverse": "cn-tech",
    # South-East Asian companies
    "grab": "sea-local", "sea": "sea-local", "garena": "sea-local", "goto": "sea-local", "agoda": "sea-local",
    "razer": "sea-local", "shopback": "sea-local", "ninjavan": "sea-local", "propertyguru": "sea-local",
    "fundingsocieties": "sea-local", "xendit": "sea-local", "nium": "sea-local", "thunes": "sea-local",
    # banks
    "hsbc": "bank", "ocbc": "bank", "uob": "bank", "gxs": "bank", "trustbank": "bank", "jpmorgan": "bank",
    # cloud / infrastructure / developer tools (added 2026-12-06)
    "elastic": "us-tech", "gitlab": "us-tech", "purestorage": "us-tech", "zscaler": "us-tech", "sentinelone": "us-tech", "rubrik": "us-tech",
    "fastly": "us-tech", "sumologic": "us-tech", "newrelic": "us-tech", "pagerduty": "us-tech", "digitalocean": "us-tech", "redis": "us-tech",
    "kong": "us-tech", "sendbird": "us-tech", "circleci": "us-tech", "netlify": "us-tech", "canonical": "us-tech",
    "wiz": "us-growth", "tailscale": "us-growth", "grafana": "us-growth", "vercel": "us-growth", "harness": "us-growth", "cockroachlabs": "us-growth",
    "clickhouse": "us-growth", "temporal": "us-growth", "linear": "us-growth", "cohere": "us-growth", "mistral": "us-growth", "fireworks": "us-growth",
    "supabase": "us-growth", "snyk": "us-growth", "pinecone": "us-growth", "posthog": "us-growth", "render": "us-growth", "railway": "us-growth",
    "modal": "us-growth", "baseten": "us-growth", "anyscale": "us-growth", "runpod": "us-growth", "lambdalabs": "us-growth",
    "fireblocks": "crypto",
    "pingcap": "cn-tech",
}
GROUP_ZH = {"us-tech": "美国成熟科技公司", "us-growth": "美国高薪成长/AI 公司", "semi": "半导体/硬件", "crypto": "加密货币",
            "trading": "交易/对冲基金", "cn-tech": "中国出海科技", "sea-local": "东南亚本土", "bank": "银行", "other": "其他"}


def company_group(key: str) -> str:
    return COMPANY_GROUP.get(key, "other")
