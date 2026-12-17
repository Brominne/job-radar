# 数据源调研：新加坡岗位（2026-11-30）

所有接口都在 2026-11-30 实测过：如实标明身份的 User-Agent、单线程、低频请求，每个 URL 都用项目自带的 RFC 9309 robots.txt 匹配器检查过。

分级说明：
- **A**：招聘系统（ATS）公开、有文档的 API
- **B**：公司招聘页自己调用的接口，无需登录、token 或签名
- **C**：从网页或订阅源里解析数据
- **D**：不可行或不被允许

## 已接入（第一批 13 家；2026-12 又接入 60 家和 10 家中国公司，见文末）

| 公司 | 级别 | 获取方式 | 新加坡在招（实测） | 每次请求数 | 覆盖范围 |
|---|---|---|---|---|---|
| Google | B | sitemap（带 ETag，用于判断下架和更新）+ `results/?location=Singapore&sort_by=date` 第一页（20 条完整记录）；robots.txt 禁止翻页，所以不翻页 | 142 | 2 + 有变化的职位数 | **新职位完整；开始跟踪前已存在的老职位只覆盖部分**，补全需要一次性全量抓取 |
| Amazon / AWS | B | `GET www.amazon.jobs/en/search.json?normalized_country_code[]=SGP&result_limit=100&sort=recent&offset=N`，列表里就有完整 JD | 124 | 2 | 完整 |
| Salesforce | B | 招聘页使用的 CDN 静态 JSON：`a.sfdcstatic.com/…/jobs_1.json`（带 ETag）；有新职位缺 JD 时再取 `jobs_2.json` | 36 | 1（304）～2 | 完整 |
| NVIDIA | B | Workday CXS：`POST nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs`，facet `locationHierarchy1=2fcb99c4…`；只对新职位取详情 | 28 | 2 + 新职位数 | 完整 |
| Tencent | B | Workday CXS：`tencent.wd1.myworkdayjobs.com/…/Tencent_Careers`，facet `locations=1c837648…`（Singapore-CapitaSky）；只对新职位取详情 | 97 | 5 + 新职位数 | 完整 |
| TikTok | B | 招聘页自用的接口：`POST api.lifeattiktok.com/api/v1/public/supplier/search/job/posts`，header `website-path: tiktok`，`location_code_list=["CT_163"]`，每页 100 条，含 JD | 746 | 8 | 完整；接口没有发布时间，**用职位 ID 的高 32 位推算**（近似） |
| Sea（Shopee / Monee / SPX） | B | `GET career.sea.com/api/user/job/list?externalEntityId=3&limit=1000&postType=1&city_ids=25`，含 JD | 451 | 1 | 完整；没有发布时间，新职位用首次发现时间代替；职位链接 `/position/{job_id}` 未经浏览器验证 |
| Garena | C | `careers.garena.com/global/careers` 服务端渲染的 `window.__NUXT__` 里有全部职位 | 30 | 1 | 完整，但**只有标题、类别、类型**，JD 要点链接看原文；页面结构改版就会失效（失效时会报错，不会误判下架） |
| Grab | C | 官网公开的 XML 订阅源 `www.grab.careers/en/jobs/xml/?rss=true`（全部职位，含 JD，约 2.7 MB），本地筛新加坡 | 107 | 1 | 完整。SmartRecruiters 的 API 被它自己的 robots.txt 禁止，所以不用 |
| Stripe | A | Greenhouse `boards-api.greenhouse.io/v1/boards/stripe/jobs`（不带 content，约 0.5 MB），本地筛选；新职位再请求 `/jobs/{id}` | 51 | 1 + 新职位数 | 完整（有 1 个职位 location 写的是 "N/A"，只在 office 字段里标了新加坡，会漏掉） |
| Databricks | A | Greenhouse `…/boards/databricks/jobs`，做法同 Stripe | 34 | 1 + 新职位数 | 完整 |
| OpenAI | A | Ashby `api.ashbyhq.com/posting-api/job-board/openai`（约 15 MB，含 JD），匹配主地点和次要地点 | 41 | 1 | 完整 |
| Airwallex | A | Ashby `…/job-board/airwallex`（约 8 MB） | 117 | 1 | 完整 |

## 不接入（6 家）及原因

| 公司 | 级别 | 原因 | 替代办法 |
|---|---|---|---|
| Meta | D | metacareers.com/robots.txt 开头写明：未经书面许可，禁止自动化收集数据 | 订阅官方职位提醒邮件 |
| Apple | D | Apple 网站使用条款明确禁止 robot、spider、page-scrape；JSON API 还要求 CSRF token | 官方职位提醒邮件 |
| Microsoft | D（暂定） | 招聘站已迁到 Eightfold（apply.careers.microsoft.com）。robots.txt 允许 `/api/pcsx/search`，但第一个普通请求就返回 429，要用会话 cookie 加 CSRF 才能访问 | 官方职位提醒邮件；以后可以再试 |
| ByteDance | D | joinbytedance.com 的 `/api/*` 在 Akamai WAF 这一层直接拦截了如实标明身份的 UA（返回 508/400） | 部分字节的职位会出现在 TikTok 站上 |
| Lazada | D | 连 robots.txt 都被阿里 WAF 拦截；另据报道，2026 年中裁员后基本没有公开职位 | 无 |
| Alibaba（含阿里云） | 介于 B 和 D 之间，**暂不接入** | talent.alibaba.com 的搜索接口要先拿会话 cookie 和 `XSRF-TOKEN`，页面还加载了阿里的 baxia 反爬脚本。技术上可行（新加坡 22 个职位，1 个请求，按发布时间排序），但处在灰色地带 | 需要的话可以单独决定是否接入 |

## 共同规则

- **调度（2026-12-02 起）**：每家公司每天抓一次，时间由公司名的哈希决定，73 家分散在一天 24 小时里（每小时最多约 5 家），不会同时访问很多网站。云端每小时检查一次哪些公司到点了（`job-tracker-crawl.timer`，每小时 :13 外加最多 15 分钟随机延迟，执行 `crawl --due`）。每次每家最多补 40 个详情；新接入的公司第一次有大量职位要补详情时，每 2 小时补一批 40 个，直到补完；Greenhouse 的公司第一次用 1 个 `?content=true` 请求代替逐个取详情。同一域名的请求间隔 ≥5 秒（加随机抖动）。
- **通道（2026-12-01 起）**：用同一套服务器的公司排成一个通道，依次抓：Greenhouse 的 28 家共用一个接口域名，Workday 按集群分（wd1、wd3、wd5…），飞书招聘的各家共用飞书的服务器，Lever、Ashby、Eightfold 各一个通道；其余每家公司自成一个通道。不同通道同时抓，最多 8 个。一个通道共用一个 HTTP 客户端，所以换到下一家公司时，同一域名的间隔照样保持。每小时那一轮里，每个通道最多发 300 个请求，也就是任何一个平台每小时最多 300 个请求。新接入的公司下一轮就做第一次抓取（原来每轮最多 4 家，已取消，由每个通道的请求上限控制）。
- 遇到 429、403、503 或验证码页时，立即停止该公司，并暂停 24 小时；不影响其他公司。
- 职位连续两次不在列表中，才标记为下架。列表规模突然减半时，判定为异常，本次不做下架判断。解析失败只记为错误，不会把职位当成下架。
- 保存含新加坡地点的职位；多地点职位只要有一个地点是新加坡就保留。**2026-12-02 起**，公开接口一次就给出全公司全部国家职位的来源（Greenhouse、Ashby、Lever、Workable、Recruitee、Jane Street，`regions = WIDE_REGIONS = ["SG", "US"]`）也保存美国职位，主要用途是雇主公布的薪资范围（美国薪资透明法，用于以后的薪资模型）。美国地点由 `common.us_location` 识别（`City, ST` 州缩写、州名、常见城市、`US`/`USA`/`United States`、`Remote - US` 等），薪资优先取职位所在国的币种（`pick_salary`）。Lever 额外解析 `salaryRange`。看板和提醒默认只显示新加坡（筛选串里没有 country 即 `SG`，`country=*` = 全部国家）。额外请求量：Ashby/Lever 等不增加（还是 1 个列表请求）；Greenhouse 每个美国职位要 1 个详情请求（带 `pay_transparency=true`），按每次 40 个、每 2 小时一批的积压规则慢慢补完。
- **抓取区域**：每个来源有一个 `regions` 属性（国家代码列表，见 `jobtracker/sources/__init__.py` 的 `regions_of`），默认 `["SG"]`，上面列的公开接口类来源是 `["SG", "US"]`；看板“抓取日志”页按区域显示和筛选。以后给某家公司加别的国家时：在它的适配器上声明 `regions = ["SG", "MY", …]`，并把它列表的服务端筛选（Workday facet、Eightfold location 等）和本地 `in_scope` 判断一起扩到这些国家。
- 每条职位都存了原始数据（`raw`），解析规则改进后可以用 `--reparse` 离线重新解析。

## 2026-12 新接入（60 家）

调研记录（接口、筛选参数、robots.txt 结论）见 `docs/candidates-2026-12.md`；查过但没接入的公司及原因在看板的“未接入”页（数据在 `jobtracker/sources/excluded.py`）。

| 方式 | 公司 |
|---|---|
| A：Greenhouse 公开 API | OKX、Binance、Coinbase、Ripple、Gemini、Squarepoint、HRT、Tower Research、Jump Trading、DRW、Point72、Virtu、QRT、Optiver、Cloudflare（按新加坡办公室筛选）、Datadog、Anthropic、MongoDB、Twilio、Okta、HubSpot、Agoda、Trust Bank、Xendit、Thunes |
| A：Ashby / Lever 公开 API | Snowflake；ShopBack、GoTo、Crypto.com、Lalamove、Ninja Van、Nium |
| A：Workable / Recruitee 公开接口 | Moomoo / Futu、Funding Societies；PatSnap |
| B：Workday CXS | OCBC、UOB、GXS Bank、Visa、Razer、HP、HPE、Broadcom、PayPal、Cisco、Mastercard、Zendesk、CrowdStrike、Adobe、Circle、PropertyGuru、Unity、Micron（808 个，第一次补详情要几天） |
| B：Eightfold | HSBC、Millennium（`/api/apply/v2`）；Qualcomm、Autodesk（`/api/pcsx`） |
| B：Oracle Recruiting Cloud | Dell |
| B：Jibe / 自有 JSON | AMD（列表里就有薪资区间）；Jane Street（`main.json`，没有发布时间） |

## 2026-12-01 飞书招聘托管站（Bambu Lab）

| 公司 | 级别 | 获取方式 | 新加坡在招（实测） | 每次请求数 | 覆盖范围 |
|---|---|---|---|---|---|
| Bambu Lab | B（要先领访客 CSRF 令牌） | ① `POST bambulab.jobs.feishu.cn/api/v1/csrf/token`，body `{"portal_entrance":1}`，令牌就在响应体里；② `POST /api/v1/search/job/posts?portal_type=6&portal_entrance=1`，header `website-path: global` / `experienced` / `campus`、`portal-channel: saas-career`、`x-csrf-token: <令牌>`，cookie `atsx-csrf-token=<同一个令牌>`，`location_code_list=["CT_163"]` 在服务端筛新加坡，每页 100 条，含 JD 和 `publish_time`（毫秒） | 2（都在 global；experienced 和 campus 没有。global 共 66 个，experienced 共 322 个） | 4（令牌 1 + 每个入口 1） | 完整。职位链接 `/{入口}/position/{id}/detail` 按站点的 URL 规律拼出，未经浏览器验证 |

- **令牌**：这是第一个要先领令牌的来源。令牌发给任何访客：不用登录，没有验证码，也没有签名，如实标明身份的 UA 第一次请求就能拿到。只带 header 不带 cookie 会返回 405，所以两样都带；令牌不在两次运行之间保存。2026-12-01 起按这种方式接入飞书招聘。Alibaba 还加载了反爬脚本，不在这次同意的范围内。
- **robots.txt**：飞书托管的站点没有 robots.txt（404，等于不限制）。职位网页本身对非浏览器 UA 返回 404 "no available cache"，只有接口能用。
- **同一套系统**：飞书招聘和 lifeattiktok.com 是同一套招聘系统，字段相同，城市代码也相同（新加坡 `CT_163`）。适配器在 `jobtracker/sources/feishu.py`，以后加一家用飞书招聘的公司，只要在 `catalog.py` 里加一行 `FeishuHire(key, name, tenant=…, portals=…)`。
- **薪资等字段**：`job_post_info` 里有 `min_salary`、`max_salary`、`currency`、`education`、`experience`，但 Bambu Lab 的职位这些字段都是空的，单位不明，所以暂不解析。
- **可以重新评估的公司**：Tiger Brokers（`excluded.py`）当时的理由之一是“飞书招聘接口要 CSRF”，按这次的决定可以重新评估。另一条理由是官网 robots.txt 写了 `Disallow: /`，但飞书站点本身没有 robots.txt。

## 2026-12-01 中国产品公司（9 家，加上面的 Bambu Lab 共 10 家）

从 38 家中国的消费硬件、AI、开发者工具和游戏公司里筛出来：先从官网首页找招聘入口，再识别背后的招聘系统。下面 9 家能按现有规则接入，只抓新加坡职位。数字是 2026-12-01 在云主机上用项目自己的客户端实测的。

| 公司 | 级别 | 获取方式 | 新加坡在招（实测） | 每次请求数 |
|---|---|---|---|---|
| Manus | B | 招聘页自用的公开接口 `GET careers.manus.im/api/trpc/applications.publicJobs?input={"json":{"locale":"en"}}`，不用登录，1 个请求取全部职位和 JD，本地筛新加坡；没有发布时间，用首次发现时间代替 | 29（全部 29 个都含新加坡） | 1 |
| 网易游戏 | A | Greenhouse `neteasegames` | 21（共 29） | 1 + 新职位数 |
| MiniMax | B（飞书令牌） | 飞书 `vrfi1sk8a0`，入口 `index`、`379481` | 6（共约 200） | 3 |
| Plaud | A | Ashby `Plaud` | 6（共 50） | 1 |
| 智元机器人 | B（飞书令牌） | 飞书 `agirobot`，入口 `socialrecruitment`、`campusrecruitment`、`internrecruitment` | 1（共 1318） | 4 |
| Zilliz | A | Lever `zilliz` | 1（共 13） | 1 |
| 影石 Insta360 | B（飞书令牌） | 飞书 `arashivision`，入口 `socialENG`、`social`、`campus` | 0（共 435；海外有东京、慕尼黑、洛杉矶） | 4 |
| 叠纸 | B（飞书令牌） | 飞书 `papergames`，入口 `social`、`campus` | 0（共 341，全在上海） | 3 |
| 正浩 EcoFlow | B（飞书令牌） | 飞书招聘站挂在自己的域名 `jobs.ecoflow.com`（`FeishuHire(domain=…)`），入口 `index` | 0（共 129） | 2 |

- **没接入的**：DeepSeek、月之暗面（Kimi）、XREAL、米哈游、创想三维、绿联、宇树，原因记在 `excluded.py`（看板的“未接入”页）。另有 20 多家（安克、石头、追觅、普渡、擎朗、莉莉丝、鹰角、库洛、智谱、阶跃、面壁、PingCAP、EMQ、Dify、涂鸦等）官网首页靠脚本渲染，没自动找到招聘入口，还没查。
- **Moka**：招聘站接口（`app.mokahr.com/api/outer/ats-apply/website/jobs/v2`）返回的是加密数据，解密要用网页脚本里的密钥，属于绕过，所以用 Moka 的公司都不接。
- **全部地区**：这 10 家全球一共约 3100 个职位，飞书接口每页 100 条、自带 JD，抓全部地区的代价很小；要做的话，建在 `regions`（`b39d4b8`）上。

## 2026-12-06 云 / 基础设施 / 开发者工具（42 家）

全部从云主机发出，用项目自己的 `PoliteClient`（同样的 robots 判定、间隔和 429 处理）。探测脚本和原始结果在 `review-lab/source-probe/`。

- **Greenhouse（23 家）**，有新加坡职位的：Pure Storage `purestorage` 12、GitLab `gitlab` 10、Zscaler `zscaler` 8、SentinelOne `sentinellabs` 6、Fireblocks `fireblocks` 6、Elastic `elastic` 4、Wiz `wizinc` 4、Rubrik `rubrik` 2、Fastly `fastly` 2、Tailscale `tailscale` 1、Sumo Logic `sumologic` 1。目前没有新加坡职位、为美国职位接入的：Grafana Labs `grafanalabs`、New Relic `newrelic`、DigitalOcean `digitalocean98`、PagerDuty `pagerduty`、Vercel `vercel`、Harness `harnessinc`、PingCAP `pingcap`、Cockroach Labs `cockroachlabs`、CircleCI `circleci`、Netlify `netlify`、Sendbird `sendbird`、Canonical `canonical`（318 个，大多写“Home based”，不标国家）。
- **Ashby（19 家）**：`api.ashbyhq.com/robots.txt` 返回 401。按 RFC 9309 和 `http.py` 的规则，4xx 等于没有 robots.txt，不限制；已接入的 OpenAI、Airwallex、Snowflake、Plaud 走的也是这个主机。有新加坡职位的：ClickHouse `clickhouse` 18（含 Cloud Performance / Database Reliability Engineer）、Mistral AI `mistral.ai` 11、Temporal `temporal` 6、Linear `linear` 6、Kong `kong` 2、Cohere `cohere` 2、Redis `redis` 2、Fireworks AI `fireworks` 2。没有新加坡职位、为美国职位接入的：Supabase、Snyk、Pinecone、PostHog、Render、Railway、Modal、Baseten、Anyscale、RunPod、Lambda（`lambda`）。Confluent 的 Ashby 看板已清空（被 IBM 收购）。
- 这些公司在新加坡招的多数是销售、售前、解决方案架构和支持；研发岗主要是 ClickHouse、Zscaler、Fireworks AI、Mistral。
- 不能接的和原因见 `excluded.py`（NodeFlair、Nutanix、ServiceNow、Couchbase、Check Point、xAI、NetApp、Fortinet、Confluent、HashiCorp 等）。Equinix、Red Hat、Workday 的 Workday 接口能用（新加坡 20 / 11 / 7 个），但 robots.txt 对不带 cookie 的请求返回 Cloudflare 验证页，规则还没完整读到，暂缓。

## 2026-12-08 试运行：Meta、字节跳动、Microsoft、JPMorgan（浏览器式会话，例外）

这三家按项目的常规规则都接不了：
- **Meta**：robots.txt 写明未经书面许可禁止自动收集。
- **字节跳动**：WAF 拦截如实标明身份的 UA。
- **Microsoft**：搜索接口要会话 cookie 和 CSRF 令牌。

2026-12-08 起先低频试运行一段时间。做法和常规来源的不同之处：

- **身份与会话**：用普通 Chrome 的 User-Agent，不再标明 PersonalJobTracker；每家的 cookie 跨次保存在 `data/browserlike/<key>.cookies`。
- **robots.txt**：不再检查（Meta 的 robots.txt 不允许，这是明知的例外）。
- **频率**：同一家两次请求之间隔 20–45 秒；每家每次最多取 25 个详情；三家之间随机间隔 2–8 分钟；每天两次。

仍然遵守的规则：
- 不过人机验证，不登录，不换 IP，不用代理。
- 遇到 403、429、验证页或被跳转到登录页，这一家立即停止，并进入常规的冷却期（24 小时，429 为 2 小时），不重试。
- 只在主节点 lhsg 上运行。

数据来源：

| 公司 | 列表 | 详情 |
|---|---|---|
| Meta | 先打开 `metacareers.com/jobsearch/?offices[0]=Singapore` 取 LSD 令牌，再调页面自用的 GraphQL 查询 `CareersJobSearchResultsDataQuery`（doc_id 失效时从页面加载的脚本里重新找） | 新职位打开详情页 `/profile/job_details/<id>/`，读 schema.org JobPosting |
| 字节跳动 | 先领访客 CSRF 令牌，再调 `jobs.bytedance.com/api/v1/search/job/posts`，按 `location_code_list=CT_163` 筛新加坡 | 列表里已有完整 JD 和发布时间 |
| Microsoft | 先打开 `apply.careers.microsoft.com/careers?location=Singapore`，取会话 cookie 和 `_csrf`，再用现有的 Eightfold pcsx 适配器 | 同 Eightfold pcsx |
| JPMorgan Chase（2026-12-08 加入） | 先打开 `jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/jobs` 取 Oracle 会话 cookie，再用现有的 Oracle HCM 适配器，新加坡地点 ID `300000000289639`。它的 WAF4SaaS 只拦不像浏览器的 UA（连 robots.txt 都 403），换成浏览器会话后正常 | 同 Oracle HCM |

实现方式：
- 代码在 `jobtracker/trial_browserlike.py`，由独立的 systemd 定时器 `job-tracker-trial.timer` 触发。
- 这三个来源不在 `catalog.py` 里，常规的定时抓取不会碰它们。
- 抓到的职位写进同一个数据库，AI 审核照常进行。

停用方法：`sudo systemctl disable --now job-tracker-trial.timer`。

**2026-12-09 字节跳动被限流。** 经过：
- 前两轮正常；
- 12-08 晚起，搜索接口读超时；
- 12-09 返回 HTTP 429。招聘页和领 CSRF 令牌那一步一直正常，只有搜索接口被限。

推测是字节自研风控按会话打分、逐步升级（UA 和 TLS 指纹对不上、请求里没有前端风控签名、数据中心 IP），而不是按次数限流。

处理：
- 暂停到 2026-12-16 09:00；
- 之后每页 10 条（和网页一致），每天只跑早上一轮；
- 任何拦截或超时都把响应头和响应体开头存到 `data/browserlike/<key>-blocked-<时间>.json`。

不换新 cookie 甩掉标记，不用隐藏自动化特征的补丁，不用住宅代理。如果 16 号仍被限，就放弃字节官网，改用 TikTok 来源，以及 MyCareersFuture（需先确认条款）。

## 2026-12-11 新加坡有业务的公司，从大到小（55 家）

目标：科技公司从大到小，多找源，包括初创公司的网站。全部从云主机发出，用 `PoliteClient`；脚本和原始结果在 `review-lab/source-probe/probe9a.py`～`probe9c.py`、`probe9b.json`。

**聚合站（找初创公司的入口）都不能用**，原因写进了“未接入”页：
- MyCareersFuture：使用条款只给访客个人使用许可，未经 SWDA 书面许可禁止缓存和链接站内内容；
- Y Combinator 职位页：网站条款禁止爬取；
- Tech in Asia、Glints：robots.txt 都返回 403；
- Careers@Gov：robots.txt 禁止职位列表所在的 `/search`；
- VC 投资组合招聘板：
  - Getro 系：数据 API 被 robots.txt 禁止；
  - Consider 系：搜索接口返回 412；
  - 东南亚 VC 的招聘板：robots.txt 直接禁止；
- HN “Who is hiring”：12 月只有 2 条新加坡职位。

所以改为直接扫各公司自己的招聘系统。约 350 家有新加坡业务的公司（大厂、中型公司、初创各档），逐个试 Greenhouse、Lever（含欧洲区）、Ashby、Workable 的公开接口，各平台单独一个客户端，同一主机请求间隔 ≥5 秒。Workable 在约 60 个请求后返回 429，该平台立即停止，没有重试。

接入有新加坡职位的 55 家（括号里是新加坡职位数，其中技术岗数）：

| 平台 | 公司 |
|---|---|
| Greenhouse | **GovTech Singapore `govtech` 272（206）**、Coupang 20（18）、StraitsX 17、Riot Games 14、Adyen 13、AirTrunk 11、WorldQuant 8、Schonfeld 7、EBANX 7、Pinterest 7、Airbnb 7、Braze 5、Mixpanel 5、Flowdesk 4、GSR `gsrmarkets` 4、Reddit 4、Cato Networks 3、Akuna Capital 3、XTX Markets 3、HeyGen 2、Recorded Future 2、Dropbox 2、Gong `gongio` 2、Tanium 2、Commvault 2、BitGo 2；各 1 个：Netskope、Collibra、Roblox、Figma、Asana、Payoneer、Moloco、Starburst、Group-IB |
| Ashby | Thoughtworks 35（24）、Sierra 12、Harvey 9、HoYoverse 9（原 Greenhouse 看板已清空，现在在 Ashby）、Notion 8、ElevenLabs 3、Amplitude 2、UiPath 2、Elliptic 2；各 1 个：Paxos、TRM Labs `trm-labs`、Sophos |
| Lever | Palantir 5、Xsolla 5、Anchorage Digital `anchorage` 5、Contentsquare 2、Amber Group 1、Megaport 1 |
| Workable | YouTrip 25、2C2P 3 |

- 新加坡职位最多的是 GovTech。它的 Greenhouse 看板公开，职位链接指向 `jobs.careers.gov.sg`。
- 这些都是公开接口，所以和之前一样也保存美国职位（`WIDE_REGIONS`）。
- 有看板、但目前没有新加坡职位的公司（Brex、Celonis、Ramp、Scale AI、Perplexity、IMC、Intercom、Glean、Xero、Fivetran 等约 100 家）这次**没有接**，名单在 `probe9b.json` 里，以后有需要再加。
- 在这四个平台上都没找到看板的公司（Revolut、Canva、Atlassian、Shopee 系之外的很多东南亚初创公司等），要逐家找招聘页背后的系统，还没做。

## 2026-12-13 初创 / 中型公司：招聘页背后的系统（第 1、2 步，8 家）

对上一轮在四个平台上没找到看板的约 90 家公司，抓了招聘页，识别背后用的系统（`review-lab/source-probe/probe9d.py/.json`）。

- **第 1 步：现成适配器，账号名上次猜错了。**
  - Workable：Love Bonito `lovebonito` 22、Sleek `careers-at-sleek` 9、Igloo `iglooinsure` 4；
  - Ashby：Mobbin `mobbin.com` 4。
- **第 2 步：新写 `jobtracker/sources/smallats.py`，三个招聘系统都有公开的职位列表，不用登录：**

  | 系统 | 接口 | 接入的公司 |
  |---|---|---|
  | Breezy HR | `{公司}.breezy.hr/json` 列表（不含 JD）；新职位再取 1 次职位页 `/p/{friendly_id}`，从 `div.description` 拿 JD | Bitdeer（新加坡约 46 个，含 AI / IT 毕业生项目） |
  | Teamtailor | `{招聘站}/jobs.rss`，1 个请求，含完整 JD 和 `tt:location` | 99.co `careers.99.co`、Osome `careers.osome.com` |
  | BambooHR | `{公司}.bamboohr.com/careers/list` 列表；新职位再取 `/careers/{id}/detail` JSON（含 JD、`datePosted`、薪资文字） | Zenlayer（新加坡 1 个，其余是美国） |

- 三个系统都按公开接口的惯例保存新加坡和美国职位（`WIDE_REGIONS`）。每个系统自成一个抓取通道（按类名分）。
- 接不了的，原因写进了“未接入”页：
  - CleverTap、MoEngage、StashAway 用 Kula；Singlife 用 Darwinbox。两个系统都没有公开接口；
  - FunPlus（Factorial）、Tazapay（Zoho Recruit）、Hypotenuse AI（Dover）还没研究；
  - Homage、Shopline 只链到 LinkedIn；
  - Silent Eight、Respond.io 目前没有新加坡职位。

## 2026-12-14 第 3 步：自建或脚本渲染的招聘页，逐家查（第一批 7 家）

四个研究代理分组调查约 60 家公司，全部从云主机用 `PoliteClient` 发请求，脚本在 `review-lab/source-probe/agentA`～`agentD/`。规则不变：robots.txt 或使用条款禁止的不接，遇到 403/429 立即停止。

**接入的 7 家：**

| 公司 | 方式 | 新加坡（技术岗） |
|---|---|---|
| Ensign InfoSecurity | Workday `ensigninfosecurity.wd3`，facet `locations=ce9d1bc3…`（Singapore）。上次 robots.txt 返回 429，这次读到了，明确 `Allow: /Ensign_Careers/` | 31（大多是安全工程、SOC） |
| Rakuten Viki | Workday `rakuten.wd1/RakutenVikiSingapore`，`locationCountry` = 新加坡 | 7（6） |
| Graviton Research Capital | Greenhouse `gravitonresearchcapital` | 10（约 4：量化开发、量化研究） |
| Grasshopper | Greenhouse `grasshopperasia` | 4（0） |
| Syfe、Endowus | 新写 `smallats.Manatal`：`{公司}.careers-page.com/?page=N` 列表页（每页 10 个，卡片上有职位 ID、城市、国家）；新职位取详情页里的 schema.org JobPosting（含 `datePosted`、JD，有时有薪资）。Manatal 的 JSON 接口对 Endowus 返回 “Legacy career page is not enabled”，所以统一走网页 | 13 / 10 |
| Moonton 沐瞳 | 飞书招聘 `moonton`，门户 `306633`（访客令牌方式） | 1（0） |

**判断口径：** Viki 和 Grasshopper 的官网条款都禁止自动抓取，但条款管的是它们自己的网站或产品（Viki 的流媒体服务、Grasshopper 官网）。职位放在 Workday 和 Greenhouse 的公开招聘站上，所以按招聘系统所在主机的 robots 和规则判断，和所有 Greenhouse 来源一样。Doctor Anywhere（职位在 OmniHR 上）是同样的情况，先标“灰色”，暂不接入。

**不接或暂缓的**，原因写进了“未接入”页：
- **不允许：**
  - Secretlab、Mighty Jaxx：条款明确禁止爬取；
  - STT GDC：条款禁止未经许可把内容存入信息检索系统；
  - Volopay：Dover 的 /api/ 被 robots.txt 禁止；
- **被拦截：** Temu、Ohmyhome；
- **没有新加坡职位：** Shein、Yellow.ai、Trax、Mitti（原 SafetyCulture）、Employment Hero、Lilith、Biofourmis；
- **职位太少、只能解析网页，暂缓：** Revolut（2 个）、WIZ.AI、Zalora / GoGoX（JazzHR）、Carro；
- **灰色：** Atlassian 的 Acceptable Use Policy 禁止 scraping；
- **待复测：**
  - Bigo：从页面脚本找到了 `manage-www.bigo.sg/api/job`，但这次探测没有获准运行；
  - Qoo10：域名从云主机解析不到；
- **没有职位列表或已停止运营：** Ryde、Validus、Jenfi、Fave、MatchMove、Partior、Hepmil、Princeton DG、Circles.Life、Spenmo、Pace。

## 2026-12-18 第 3 步：金融科技 / 加密组（4 家）

| 公司 | 方式 | 新加坡（技术岗） |
|---|---|---|
| Tiger Brokers 老虎证券 | 飞书招聘 `tigertech`，门户 `index`（访客令牌方式，同其他飞书来源）。官网 robots.txt 是 `Disallow: /`，所以不走官网 | 13（约 1） |
| Coinhako | Ashby `sbi-coinhako` | 3（1） |
| QCP | Workable `qcp-group` | 4～8（约 2） |
| M-DAQ | 新写 `smallats.CardPage`：从招聘页的职位卡片取标题、地点、链接；新职位取职位页。M-DAQ 的 JSON-LD 是手写的，JSON 不合法，description 和地址都是空的，所以 JD 取页面正文 `w-richtext`，发布日期从 JSON-LD 文本里按字段名取，地点用卡片上的 | 约 17（约 4：SRE、软件工程、产品） |

**不接的：**
- 被拦截：Kredivo、HashKey 返回 403；
- 不允许：Independent Reserve 的条款禁止爬取；
- 暂缓：Sygnum 的列表里没有 JD；
- 没有新加坡职位：Bybit、Cobo、Luno、Rapyd；
- 只链到 LinkedIn：Matrixport、Advance / Atome。

另外：Cobo 用的 Moka 区域主机 `hire-r1.mokahr.com` 返回的是明文 JSON，不是 `app.mokahr.com` 那种加密数据，以后遇到用 Moka 的公司可以先试这个主机。
