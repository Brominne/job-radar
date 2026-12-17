# Job Radar · 新加坡

个人用的职位雷达。只抓取大科技公司**新加坡**的岗位，方式低频、合规；数据存在本地 SQLite，配一个可以筛选的看板。

- 看板：<https://raspberrypi.<tailnet>.ts.net/jobs/>（仅 tailnet 内可访问）/ 家里局域网 <http://<lan-ip>:8080/jobs/>
- 代码：Pi 上的 `~/job-tracker`；开发副本在 Windows 的 `C:\Users\Administrator\job-tracker`
- 数据库：Pi 上的 `~/job-tracker/data/jobs.db`（SQLite，WAL 模式）
- 依赖：只用 Python 3.9 标准库；前端是原生 JS，不需要构建

## 跟踪哪些公司、怎么抓

已接入 13 家：Google、Amazon/AWS、Salesforce、NVIDIA、Tencent、TikTok、Sea（Shopee/Monee/SPX）、Garena、Grab、Stripe、Databricks、OpenAI、Airwallex。

每家用什么接口、能覆盖多少，以及**不接入的 6 家（Meta、Apple、Microsoft、ByteDance、Lazada、Alibaba）为什么不接**，都写在 [docs/sources.md](docs/sources.md)。看板的“抓取日志”页也列出了每家的获取方式和覆盖范围。

几条共同原则：
- 优先用招聘系统公开的 API（Greenhouse / Ashby）；其次用公司招聘页自己调用、不需要登录也不需要签名的接口。
- 每个 URL 先过 robots.txt 检查。用的是项目自己实现的 RFC 9309 匹配器，因为 Python 标准库的 `urllib.robotparser` 会把 Google 的 `Disallow: /?` 误读成 `Disallow: /`。
- 单线程；同一域名的请求至少间隔 5–8 秒；User-Agent 如实标明身份；用 gzip；能用 ETag 就用。
- 遇到 429、403、503 或验证码页时，停止抓这家公司，并暂停它 24 小时。
- 定时任务 `job-tracker-crawl.timer` 每小时检查一次，每家公司每天抓一次，73 家的时间错开分布在一天里（见 `docs/sources.md`）。
- 职位连续两次不在列表里才标为下架；列表突然少了一半以上时，不做下架判断。

Google 比较特殊：robots.txt 禁止翻页，所以只读 sitemap，加上“新加坡筛选 + 按时间排序”的第一页（最新 20 个）。新发布的职位都能看到；开始跟踪之前就已经存在的老职位，需要以后做一次性全量补全。

## 数据结构

| 表 | 内容 | 谁来写 |
|---|---|---|
| `sources` | 每家公司一行，记录冷却时间和首次运行时间（`baseline_at`） | 爬虫 |
| `jobs` | 每个职位一行：标题、部门/子品牌（`org`）、地点、级别、经验年限、学历、薪资、摘要、各段 JD（HTML）、发布和更新时间、`first_seen` / `last_seen` / `status` / `closed_at`、`content_hash`、`raw`（原始数据） | 爬虫 |
| `job_locations` | 职位和地点一对多（城市、州/省、国家代码） | 爬虫 |
| `job_tags` | 技能和方向标签，按规则从标题和 JD 里提取 | 爬虫 |
| `job_events` | 历史记录：new / updated / closed / reopened / stage | 爬虫 + 你 |
| `user_state` | **你自己的数据**：阶段（收藏/准备投/已投递/面试中/Offer/已结束/不感兴趣）和备注 | 只有你 |
| `crawl_runs` | 每次运行每家公司的统计：请求数、新增、更新、下架、网站显示的总数 | 爬虫 |
| `jobs_fts` | FTS5 全文索引（标题、部门、地点、正文） | 爬虫 |

`user_state` 单独成表，所以重新抓取永远不会覆盖你的标记和备注。

有几个字段是推断出来的：
- `level`：来源给了级别就用来源的；没有的话按最低经验年限推断（≤2 年初级，3–7 年中级，8–12 年高级，13 年以上总监+），标题里有 intern 的算实习。
- `posted_at`：TikTok 用职位 ID 推算。Sea 和 Garena 不提供发布时间，开始跟踪之后新出现的职位记为首次发现时间，开始跟踪之前就有的留空。
- `salary_*`：从 JD 里“US: $138000 - $200000 (USD)”这类文字解析出来，新加坡的职位一般没有。

## 常用命令（在 Pi 上，先 `cd ~/job-tracker`）

```bash
python3 -m jobtracker.crawl                  # 手动跑一次（所有公司）
python3 -m jobtracker.crawl --source tiktok  # 只跑一家（--source 可以写多个）
python3 -m jobtracker.crawl --list           # 列出所有来源和各自的获取方式
python3 -m jobtracker.crawl --reparse        # 改了解析逻辑后，用存下来的原始数据重新解析，不发网络请求
python3 -m jobtracker.crawl --prune          # 先备份数据库，再删掉不含新加坡的职位
systemctl list-timers job-tracker-crawl.timer
journalctl -u job-tracker-crawl -n 80        # 定时抓取的日志
sudo systemctl restart job-tracker           # 改了前端或后端之后重启
sqlite3 data/jobs.db                         # 直接查数据库
```

想自己处理数据，可以在看板上按当前筛选条件点“导出 CSV”，也可以直接读 `data/jobs.db`。

## 界面约定

- 云主机（Lighthouse SG）网关下的所有网页应用，左上角都要有「← 网关」返回按钮，指向网关首页 `/`，桌面和手机都要有：
  - 桌面显示「← 网关 /」，后面接应用名；
  - 手机只显示箭头，点击区域占满顶栏高度。
  - 这里的实现是 `web/index.html` 的 `.back-gw`。只有挂在 `/jobs/` 这样的子路径下时才显示；备机直接从根路径提供服务，`/` 就是本应用，所以隐藏。

## 部署

```bash
deploy/deploy.sh           # 在 Windows 的 Git Bash 里运行：同步代码并重启看板
deploy/deploy.sh --first   # 首次部署：另外会备份并清理范围外的数据、跑一次全量抓取、启用定时任务
```

- systemd 单元：`deploy/job-tracker.service`（看板，监听 127.0.0.1:8087）、`deploy/job-tracker-crawl.{service,timer}`
- nginx：`deploy/nginx-jobs.conf` 已经插入 `/etc/nginx/sites-available/git-status`，把 `/jobs/` 反代到 8087；改之前的配置备份在 `/etc/nginx/git-status.bak-*`
- Tailscale serve 已经把整个 8080 端口暴露在 tailnet 里，不需要再配置

## API

```
GET  /api/stats                 汇总数字，以及每家公司的获取方式、覆盖范围、上次运行结果
GET  /api/jobs?q=&status=open|closed|all&source=tiktok,grab&country=SG&org=&level=1,2&degree=&tag=python,ml
               &remote=1&salary=1&years_max=5&posted_days=7&found_days=1
               &stage=|none|marked|starred|...|all&sort=posted|relevance|found|updated|salary|years|title
               &limit=50&offset=0
GET  /api/facets?<同上>        每个分面的计数（算某个分面时不套用它自己的筛选条件）
GET  /api/jobs/<id>
POST /api/jobs/<id>/state       {"stage": "applied", "note": "..."}
GET  /api/board
GET  /api/runs
GET  /api/export.csv?<同上>
```

## 加新的数据源

如果公司用的是 Greenhouse、Ashby、Lever、Workday 或 SmartRecruiters，只需要在 `jobtracker/sources/catalog.py` 里加一行配置，比如 `Greenhouse("key", "名字", board="...")`。

其他公司要在 `sources/` 下写一个 adapter：
- 实现 `list_postings(client, state)`，返回 `ListingResult`；
- 列表里没有 JD 的，再实现 `fetch_detail`；
- 记录统一用 `common.make_record()` 来构造。

接入之前，先把调研结论写进 `docs/sources.md`：用哪个接口、robots.txt 是否允许、每次要发多少请求、能覆盖多少。
