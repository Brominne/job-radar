# 候选数据源调研（2026-12-01，约 100 家科技 / 金融科技 / 银行 / 量化公司）

全部请求都从云端 lhsg 发出（如实标明身份的 UA，先查 robots.txt，同一主机间隔 ≥ 6 秒，每家最多约 6 个请求，遇到 403/429/验证页立即停止）。没有任何请求从家里的 IP 发出。新加坡在招数是当天的快照。分级同 `docs/sources.md`（A = ATS 公开 API，B = 招聘页自用接口，C = 解析网页，D = 不可行或不被允许）。

调研中的三次失误（都只多发了 1 个请求，已经停止）：Dell 的 301 跳转在取 robots.txt 之前先访问了一次 `enterpriseplatform.dell.com`（该主机 robots.txt 为 404，即允许）；`people-jobs.com/aspire/`（robots 禁止）和 `comeet.com/jobs/rapyd/…`（robots.txt 返回 504）各被请求了一次。

## 第一档：现有适配器，只需配置（A / B，robots 明确允许）

**Greenhouse** `GET boards-api.greenhouse.io/v1/boards/{slug}/jobs`，本地按 `location.name` 含 Singapore 筛选，新职位再取详情。首次运行可以改用一次 `?content=true` 代替逐个取详情。

| 公司 | slug | 新加坡在招 | 备注 |
|---|---|---|---|
| OKX | `okx` | 171 | 很多是 "Hong Kong; Singapore" |
| Binance | `binance` | 115 | 很多是亚太多地远程，数字偏高 |
| Squarepoint | `squarepointcapital` | 46 | 有长期常驻职位 |
| Cloudflare | `cloudflare` | 40 | **必须按 office 19992 筛**（用 `/offices` 接口），按 location 只能找到 1 个 |
| HRT | `wehrtyou` | 22 | |
| Datadog | `datadog` | 21 | 按 location 筛（按 office 会误收 4 个） |
| Tower Research | `towerresearchcapital` | 20 | |
| Jump Trading | `jumptrading` | 17 | |
| DRW | `drweng` | 15 | |
| Point72（含 Cubist） | `point72` | 13 | |
| Virtu | `virtu` | 13 | |
| Agoda | `agoda` | 12 | |
| Trust Bank | `trustbank` | 11 | 全部在新加坡 |
| Anthropic | `anthropic` | 9 | |
| QRT | `quberesearchandtechnologies` | 9 | |
| Coinbase | `coinbase` | 9 | "Remote/Hybrid - Singapore" |
| Xendit | `xendit` | 9 | 多为多国职位 |
| MongoDB | `mongodb` | 8 | |
| Twilio | `twilio` | 8 | 全部 "Remote - Singapore" |
| Thunes | `thunes` | 8 | |
| Ripple | `ripple` | 8 | |
| Okta | `okta` | 5 | |
| Optiver | `optiverus` | 5 | |
| HubSpot | `hubspotjobs` | 2 | |
| Gemini | `gemini` | 2 | |

**Ashby**：Snowflake（`snowflake`，7，地点写作 `SG-Singapore`）。

**Lever** `GET api.lever.co/v0/postings/{slug}?mode=json`（含 JD，1 个请求）。适配器还要匹配 `country == "SG"`（Ninja Van 有职位只写了 "Alexandra Road"）。

| 公司 | slug | 新加坡在招 |
|---|---|---|
| ShopBack | `shopback-2` | 16 |
| GoTo / Gojek | `GoToGroup` | 11 |
| Crypto.com | `crypto` | 10 |
| Lalamove | `lalamove` | 9 |
| Ninja Van | `ninjavan` | 8 |
| Nium | `nium` | 7 |

**Workday CXS** `POST {host}/wday/cxs/{tenant}/{site}/jobs`。新加坡的国家 id 在所有租户里都是 `80938777cac5440fab50d729f9634969`，但 facet 名各家不同。没有国家 facet 的租户只能用地点 id（地点 id 可能变，建议每天用一次不带筛选的请求刷新 facet）。

| 公司 | host / tenant / site | 新加坡筛选 | 在招 |
|---|---|---|---|
| OCBC | `ocbc.wd102` / ocbc / External | `Country` | 556（含 120 个实习） |
| UOB | `uobgroup.wd3` / uobgroup / UOBExternal | `locationCountry`；科技：`jobFamilyGroup` Technology `01f540cd75530101fd726e6fa6760001`、AI & Data `01f540cd75530101fd726fa45c580000` | 372（科技 130） |
| Visa | `visa.wd5` / visa / Visa | `locationCountry` | 88 |
| Razer | `razer.wd3` / razer / Careers | `locationCountry` | 70 |
| HP Inc | `hp.wd5` / hp / ExternalCareerSite | `Location_Country` | 64 |
| HPE | `hpe.wd5` / hpe / Jobsathpe | `locations` × 6（`62b0c47c914b01e1610e0f9208243b5d`、`acac3e510b17015a0116569fd92b2e47`、`62b0c47c914b01bfd6a7e5aa0724fe56`、`2e0d9cc9554b0173c5c27c5d442c5d56`、`f607629c2aa101bbc21e543a442cdf57`、`e69f9781661b1021919997ed9583ac00`） | 50 |
| Broadcom | `broadcom.wd1` / broadcom / External_Career | `locations`：`f41b63ba81cd4b3688c8f6d066c32f90`、`58c0daa1de2a4096bdb1fbdb6e37e9c7`、`72269b4403834df189040e857e3bac87` | 41 |
| PayPal | `paypal.wd1` / paypal / jobs | `locations` `bcdc9518960a016e43bdacab2d24d499` | 35 |
| Cisco | `cisco.wd5` / cisco / Cisco_Careers | `locations` `8676de3331b41001f4ec3d58aaa20000` | 30 |
| Mastercard | `mastercard.wd1` / mastercard / CorporateCareers | `locations`：`8eab563831bf10acbda112b729c11c9a`、`1edf9c01a388494197e173a7d35c6dfb` | 21 |
| Zendesk | `zendesk.wd1` / zendesk / zendesk | `locationCountry` | 12 |
| CrowdStrike | `crowdstrike.wd5` / crowdstrike / crowdstrikecareers | `locationCountry` | 7 |
| GXS Bank | `gxs.wd3` / gxs / GXS | 全部在新加坡（同租户的 GX_Bank 是马来西亚，别混） | 6 |
| Adobe | `adobe.wd5` / adobe / external_experienced | `locationCountry` | 5 |
| Circle | `circle.wd1` / circle / Circle | `locations` `2fc8b1ba0bb010011e17a66a28c20000` | 3 |
| PropertyGuru | `propertyguru.wd105` / propertyguru / PropertyGuru | `locations` `49dccaf891941003d56ade93a3310000` | 3 |
| Unity | `unitytech.wd1` / unitytech / Unity | `locations` `5dbddbc012431001a9239bfd563f0000` | 3 |
| Micron | `micron.wd1` / micron / External | `locations` × 5（Fab 10A/10N/10W、Greenwich、MSB）；或允许抓取的 `External/siteMap.xml`（1 个请求，URL 含 Singapore 的正好 808 个） | **808**（大部分是晶圆厂工程） |

OCBC 的科技类 `Job_Function` id 和 DBS、Citi 的 facet 见下面“需要决定”一节。

## 第二档：需要写小适配器（A / B，robots 允许）

| 平台 | 公司（新加坡在招） | 接口 |
|---|---|---|
| Eightfold `apply/v2` | HSBC（70）、Millennium（22） | `GET {host}/api/apply/v2/jobs?domain={d}&location=Singapore&start=N&num=10&sort_by=timestamp`（每页最多 10 条，无 JD）；详情 `/api/apply/v2/jobs/{id}?domain={d}`。HSBC：`portal.careers.hsbc.com`，domain `hsbc.com`；Millennium：`mlp.eightfold.ai`，domain `mlp.com` |
| Eightfold `pcsx` | Qualcomm（30）、Autodesk（18） | `GET {host}/api/pcsx/search?domain={d}&query=&location=Singapore&start=N&sort_by=timestamp`；详情 `/api/pcsx/position_details?position_id={id}&domain={d}&hl=en`。只保留 `standardizedLocations` 含 Singapore 的。Qualcomm：`careers.qualcomm.com`；Autodesk：`autodesk.eightfold.ai` |
| Oracle HCM（Candidate Experience REST） | Dell（31）；Oracle 本身（维护中，待复测） | `GET {host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={CX_n},limit=25,location=Singapore,sortBy=POSTING_DATES_DESC`；详情 `recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id="{Id}",siteNumber={CX_n}`。Dell：`enterpriseplatform.dell.com`、`CX_1001`，新加坡 locationId `300000000471332` |
| Jibe（AMD） | AMD（47） | `GET careers.amd.com/api/jobs?country=Singapore&page=1&limit=100&sortBy=posted_date&descending=true&internal=false`，1 个请求含完整 JD；robots `crawl-delay: 5` |
| Workable 小部件 | Moomoo / Futu（31）、Funding Societies（22） | `GET apply.workable.com/api/v1/widget/accounts/{acct}?details=true`，含 JD，本地按 country 筛选 |
| Recruitee | PatSnap（25） | `GET careers.patsnap.com/api/offers/`，含 JD、`published_at`，按 `country_code == "SG"` 筛选 |
| 自有 JSON | Jane Street（15） | `GET www.janestreet.com/jobs/main.json`，按 `city == "SGP"` 筛选；JD 在 `overview` 里，没有发布时间 |

## 待定

- **robots.txt 字面允许、但明显不想被抓（灰色地带）**：这几家的 robots 禁止招聘页 HTML，但没有禁止它背后的 `/wday/cxs/` 接口。
  - DBS（285，`dbs.wd3` / dbs / DBS_Careers，`locationCountry`；科技 `jobFamily` Technology `7c4ba0705e5d017ad85cd065f22cd410` 等，约 93）
  - Citi（246，`citi.wd5` / citi / `2`，`Country_and_Jurisdiction`；科技 `jobFamilyGroup` `e32326e1708d01575bddff0c120102c1`，64）
  - Palo Alto Networks（约 33，`paloaltonetworks.wd5` / panwexternalcareers）
- **Goldman Sachs（28）**：GraphQL `api-higher.gs.com` 没有 robots.txt，1 个请求就能拿到含 JD 的全部职位；但 higher.gs.com 的 robots 只允许 `/roles/`，校友站条款禁止 bot。
- **IBM（36）**：列表接口允许，但详情页有 AWS WAF 验证，只能拿到标题、日期和链接，拿不到 JD。
- **规模**：Micron 808 个（是全量抓还是只要部分职位族，比如 Information Systems、实习）；OCBC 和 UOB 是全量还是只要科技类（OCBC 的科技 `Job_Function`：Software Engineering `c40c684469f61007e1a03fc7fe700000`、Infrastructure Engineering `c40c684469f61007e1a0482fc7630000`、Cyber Engineering `d1a6e20f23c01005b61b89ee18bc0000`、Data Science `d1a6e20f23c01005b61bba99efc60000`、Technology Architecture `c40c684469f61007e1a043fb98b60000`、Application Development `c40c684469f61007e19fc10f79660000`、Data Analytics `7538fd06c403100171301fe6a7880000`、Business Analysis `c40c684469f61007e1a8033a07cb0000`、Product Owner `d1a6e20f23c01005b61d7b6bc8f50000`；列表可能不全）。
- **C 级（解析网页，改版就会失效）**：
  - Standard Chartered（约 85）：sitemap 加详情 HTML，没有发布时间，主城市不是新加坡的职位会漏掉
  - Delivery Hero / foodpanda（56）：Attrax HTML，`options=1181`
  - Endowus（约 10）、Syfe（约 20–40）：Manatal HTML
  - Carousell（25）：只能抓 SmartRecruiters 的 HTML，而它的 API 是 robots 禁止的，抓 HTML 等于绕开对方的意图
  - Shopify（4）、Rippling（2）、Atlassian（1）、StashAway：数量太少

## 不接入

| 原因 | 公司 |
|---|---|
| 连 robots.txt 或第一个请求就被 WAF / Cloudflare 拦截 | SAP、JPMorgan（Oracle WAF4SaaS）、Citadel、Citadel Securities、Revolut、Canva |
| 接口需要会话 / 授权 | Morgan Stanley（Eightfold "Not authorized for PCSX"，和 Microsoft 一样） |
| robots 禁止 | Uber（`*/api/`）、Xiaomi（`/api/`）、Tiger Brokers（`Disallow: /`）、Wise（`/jobs?*`，SmartRecruiters API 也禁止）、Aspire |
| 条款禁止 bot | Ant International |
| 请求需要签名 | Trip.com（`c-sign`） |
| 没有官方可抓的列表 | Huawei（只有中国站）、Atome（只链接到 LinkedIn）、Rapyd（Comeet + Incapsula）、Alibaba Cloud（仍然需要 cookie + XSRF + baxia，不变） |
| 目前没有新加坡职位 | Intel、Scale AI、Perplexity、IMC、Flow Traders、Two Sigma、Booking.com、SHEIN、Bybit、Kraken |
| 待复测 | Oracle（计划维护中，HTTP 502）、Deel（Ashby 看板已空，新来源未找到） |
