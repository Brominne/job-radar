# Job Radar 运维手册（v2，主备架构）

## 地址

| 用途 | 地址 | 说明 |
|---|---|---|
| **看板（主）** | <https://lighthouse-sg.<tailnet>.ts.net/> | 腾讯云 Lighthouse 新加坡，tailnet 内 HTTPS，可读写 |
| 看板（备） | <http://<standby-tailscale-ip>:8087/>（desktop-wsl） | 只读，顶部数据为最近一次同步的时间 |
| SSH 主机 | `ssh lhsg`（本机 Git Bash；WSL 里同名） | 公网 22 端口已关，只能经 Tailscale 访问 |

## 角色

- `data/ROLE` 决定角色：`primary` 可写、负责抓取；`standby` 只读、不抓取。同一时间只有一边是 primary。
- 云端（primary）：
  - 爬虫 `job-tracker-crawl.timer`：每小时 :13（外加最多 15 分钟随机延迟）检查哪些公司到点了；每家公司每天一次、时间错开，积压的详情每 2 小时补一批（规则见 `docs/sources.md`“共同规则”）；
  - 看板 `job-tracker.service`，监听 127.0.0.1:8087，由 `tailscale serve` 对 tailnet 提供 HTTPS。
- desktop-wsl（standby）：
  - `jt-sync.timer`：每 15 分钟用 `sqlite3_rsync` 从云端拉一次数据；
  - `jt-backup.timer`：每天 03:41 做一份带日期的备份，存在 `~/job-tracker/backups/`，保留 30 天；
  - 只读看板。

## 常用命令（在本机 `C:\Users\Administrator\job-tracker` 的 Git Bash 里执行）

```bash
deploy/deploy.sh cloud [--enable-crawl]   # 更新云端代码并重启看板
deploy/deploy.sh standby                  # 更新备机代码和定时任务
deploy/failover.sh status                 # 两边的角色、服务、同步时间
deploy/failover.sh takeover               # 云端故障：备机接管（变为可写，但仍不抓取）
deploy/failover.sh failback               # 云端恢复：备机数据推回云端，云端重新成为主机
ssh lhsg 'journalctl -u job-tracker-crawl -n 80 --no-pager'   # 最近一次抓取的日志
python -m unittest discover -s tests -v   # 解析器回归测试
```

## AI 审核

- 在本机运行（agy 和 Claude Code 都装在这台电脑上）。待审队列从云端取，结果经 SSH 写回云端主库，所有连接都由本机发起。
- 引擎顺序在 `C:\Users\Administrator\review-lab\plan.json` 里配置：先 agy（argon → neon → hydrogen，每批 10 条；argon 自 2026-12-01 起已从 agy 下架，会自动跳过），最后才用 Claude Haiku（每批 10 条）。这个选择依据的是 `review-lab/bench-report-round2.md`。
- Claude 的 5 小时用量到 90% 自动暂停（留 10%），7 天用量到 95% 暂停；额度重置后自动继续。agy 额度用完冷却 1 小时，之后仍优先用 agy。
- 进度：
  - `C:\Users\Administrator\review-lab\progress.md`，每批更新一次，`progress.json` 是同样内容的机器可读版本；
  - 或者执行 `python -m jobtracker.review status`。
- 停止：在 `review-lab` 下新建一个名为 `STOP` 的文件，当前这一批审完后就会停。
- **定时平扫（每 5 小时）**：开机登录后，启动文件夹里的快捷方式 `JobRadar review sweep` 会用 `pythonw`（不弹窗）运行 `deploy/desktop/review-sweep.py`。
  - 每次平扫：先由程序取出云端所有未审核或内容有变化的职位，再按上面的顺序（agy 先，Claude 后，Claude 留 10%）一批批审；队列空了就结束，最长 4.5 小时，不会和下一次重叠。
  - 按墙上时间计时：电脑睡眠错过的平扫，唤醒后马上补跑。有别的审核在跑（`run.lock` 里的进程还活着）就 15 分钟后再试；进程已死的锁会被自动接管。
  - 日志 `review-lab/sweep.log`；循环进程的 pid 在 `review-lab/sweep-loop.pid`。
  - 安装或重装：`powershell -File deploy/desktop/install-review-sweep.ps1`（不需要管理员权限）。**改了 `jobtracker/review/` 的代码后要结束那个 pythonw 进程再重装**，否则循环还在用旧代码。
  - 立即补一次：`python deploy/desktop/review-sweep.py --once`。
- agy 的模型会变：`agy models` 查看当前可用的模型。某个引擎不可用（模型下架、未登录，或连续 3 次没有输出）时只会让这个引擎冷却 1 小时，不会把职位算作失败。
- **现在线上用的是本机微调的小模型**（Qwen3-4B，Ollama 提供服务）。`plan.json` 里的 `chain` 写的是引擎键（`jobtracker/review/engines.py` 的 `ENGINES`）：`ollama-v2c` = 模型 `jr-v2c-q8`（v2 字段）；`ollama-v3` = 模型 `jr-v3-q8`（多三个字段：岗位大类 `job_family`、路线 `track`、标准职级 `std_level`）。每个模型只会收到它训练时用的那版提示词和输出格式（`local.py` 的 `SPECS`，按模型名里的 `-v3` 区分）。`rereview_unless_engine` 是 `review_engine` 的前缀：不以它开头的已审职位会被重审。
- 数据库里的标记：
  - `jobs.review_status = 'verified'` 且 `reviewed_hash = content_hash`：当前内容已审核；
  - `invalid`：同一内容失败 3 次后放弃；
  - `derived_fields`：AI 给出的各字段结果，含证据和是否被采用（来源提供的字段不会被覆盖）；
  - `job_reviews`：每次审核的原始结果；`status = 'test'` 是基准测试数据，从不被采用；
  - `review_calls`：每次调用的 token 用量和 Claude 的额度占比。

## 薪资估算（2026-12-05 起）

- 职位没写薪资时，看板显示带“估”字的估算区间（新元月薪，年 Base ÷ 12）。只估**新加坡的技术类岗位**（软件、硬件、数据科学、产品、设计、技术项目经理，含工程经理）；销售类、非技术岗位、实习、合同工、技术员、副总裁以上不估。鼠标悬停或打开详情能看到依据和典型误差。
- 代码在 `jobtracker/salary/`：`estimate.py`（估算，纯标准库）、`taxonomy.py`（岗位大类、标准职级、标题规则）、`model.json`（数据：各公司职级阶梯、新加坡/美国比例、岗位系数）。服务每次读职位列表时现算，库里不存估算值；换了 `model.json` 不用重启。
- 取值顺序：职位写明的薪资 → AI 审核从原文读出的薪资 → 模型估算。AI 审核以前自己猜的薪资不再显示。
- 岗位大类、路线用 AI 审核的字段（没有时退回标题规则）；职级在标题有职级词时用规则，否则用 AI 的标准职级。
- 依据和实测误差见 `docs/salary-diagnostics.md`。更新数据后重新生成（在 WSL 里，`~/sft/.venv` 有 numpy/pandas；输入是 `~/review-lab/salary/` 下两份只读副本）：
  ```
  cd /mnt/c/Users/Administrator/job-tracker
  ~/sft/.venv/bin/python -m training.salary.build_samples --jobs <jobs 副本> --levels <levels 副本> --out <输出目录>
  ~/sft/.venv/bin/python -m training.salary.diagnose --db <输出目录>/salary.db --out <输出目录> --report docs/salary-diagnostics.md
  ~/sft/.venv/bin/python -m training.salary.export_model --db <输出目录>/salary.db      # 写 jobtracker/salary/model.json
  ```
  然后跑测试、提交、`deploy/deploy.sh cloud` 和 `standby`。
- **职位写的是别的地点的薪资**（“新加坡；纽约”的职位只写了美元区间）：这条薪资算那个国家的，不算新加坡的。列表里先显示新加坡的估算，写明的薪资带国家名显示；没有估算时显示写明的薪资并标出国家（`sources.common.pay_country`，接口字段 `pay_elsewhere`）。正文里明说“如在纽约”而职位根本不在美国的，不记为这条职位的薪资（`sources.common.stated_pay`）。
- **第 ⑤ 档：联网检索整理的薪资表**（`jobtracker/salary/web.json`，2026-12-06 起）。`model.json` 里完全没有数据的公司（OCBC、UOB、Binance、Razer、HP 等）和职级超出已有阶梯的职位，用 Opus 联网检索（招聘网站上的薪资区间、MyCareersFuture、薪资爆料）按“公司 × 岗位大类 × 职级”整理出的新加坡月薪表来估，只在前四档都没有数据时使用，标“仅供参考”。对照检验（9 家有真实新加坡阶梯的公司、禁用 levels.fyi）：平均误差 11%，76% 在 ±20% 内。更新（用 Claude 订阅额度，约 45 次调用）：
  ```
  python -m training.distill_salary cells --live <新加坡职位列表 JSON> --jobs <jobs 副本> --out <目录>   # 要查哪些格子
  python -m training.distill_salary run --out <目录> --set control     # 对照：有真实阶梯的公司
  python -m training.distill_salary run --out <目录> --set prod        # 没数据的公司
  python -m training.distill_salary table --out <目录> --version <日期>  # -> <目录>/web.json，拷到 jobtracker/salary/web.json
  ```
  每个格子的来源链接在 `<目录>/web-cells.json`。检索时的网页请求从运行它的这台机器发出。
- **Levels.fyi 数据直接参与估算**（2026-12-06 起）：线上的估算在服务器上直接读 `data/levels.db`，按离线工具同样的规则（`jobtracker/salary/levelmap.py` 把公司职级对到标准职级，Base 按职级做单调化，`levels_ref.py`）算出各公司的阶梯；同一条阶梯以 `levels.db` 为准，`model.json` 里没有的公司直接补上（新加坡数据算第 ① 档，只有美国数据就按同类公司的新加坡/美国比例算第 ②b 档）。`levels.db` 一变，估算自动重算，不用重建模型；备机的同步脚本也同步 `levels.db`。新加坡/美国比例和岗位系数仍是离线拟合的（`model.json`），想让新公司也有自己的比例，再按上面的命令重建一次即可。
- **Levels.fyi 补拉**（`jobtracker/salary/levels_pull.py`，云端 `job-tracker-levels.timer`，每天 10:23 左右）。Levels.fyi 的 MCP 接口按账号每月限额（免费档），12 月 2 日的全量拉取用完了 12 月的额度。补拉对象：有新加坡职位但从没匹配到 Levels 公司的（Dell 和 12 月 5 日后新接入的那批），以及有公司页但没拉到薪资的（OCBC、UOB、Razer、HP、HPE、Airwallex 等——全量拉取只给有职级阶梯的公司拉薪资）。2027-01-01 前不发请求；之后每天先用 1 个请求看额度是否恢复，恢复后一次补完（上限 400 个请求，预计 250 个左右；额度中途用完会从断点续），写入 `data/levels.db`（写前备份到 `backups/levels-before-topup-*.db`），完成后写 `data/levels-topup.done`，之后每天直接跳过。写入后估算自动用上（见上一条）。进度也报到 Task Monitor（任务 “Levels.fyi 补拉”）。不想再补拉：`ssh lhsg sudo systemctl disable --now job-tracker-levels.timer`。

## 职位提醒（每日邮件）

- 在看板“职位”页设好筛选条件，点 **保存为提醒**；“提醒”页（`#alerts`）里查看、预览、暂停、删除。数据在主库的 `alerts`、`alert_sends`、`alert_runs` 表。
- 每条提醒有自己的推送时间（新加坡时间）：每天一个或多个时刻（`daily@08:30,18:00`）、每 N 小时（`every@6h`）或每周某天（`weekly@1@09:00`），在“保存为提醒”对话框里选，之后可在“提醒”页点“修改”。云端 `job-tracker-alerts.timer` 每 15 分钟运行一次 `python3 -m jobtracker.alerts send`，把到点的提醒合并成一封邮件。
- 每次推送的内容：这条提醒**上次推送之后新入库**、符合条件的职位（新接入公司首次抓到的也算）；还在等 AI 审核的顺延到下一次（最多等 24 小时）；每个职位每条提醒只发一次；没有匹配就不发信；SMTP 出错时不记为已推送，15 分钟后重试。只有主机发信。
- 匹配逻辑是 `web/app.js` 筛选和搜索的 Python 移植（`jobtracker/alerts.py`）；“提醒”页把服务端和页面各自算出的 7 天匹配数并排显示，不一致会标黄。
- 邮件设置（一次性，只保存在云端 `data/smtp.json`，权限 600，不进 git、不同步到备机）：
  `ssh -t lhsg "cd ~/job-tracker && python3 -m jobtracker.alerts setup-email"`
  Gmail 需要先开两步验证，再到 https://myaccount.google.com/apppasswords 生成应用专用密码。配置完会自动发一封测试邮件。
- 其他命令（在云端 `~/job-tracker` 里）：`python3 -m jobtracker.alerts send --dry-run`（只打印不发送）、`... test`（发测试邮件）、`... preview <id>`。

## 故障时

| 情况 | 处理 |
|---|---|
| 某家公司抓取被拒或限流 | 自动暂停这家公司 24 小时，抓取日志里标红；不影响其他公司 |
| 某家公司数据格式变了 | 不符合数据约定的那一轮不写入、也不判断下架；覆盖率骤降会在日志里提醒。修好解析器后执行 `python3 -m jobtracker.crawl --reparse` 离线重新解析 |
| 云端整机故障 | `deploy/failover.sh takeover`；恢复后执行 `failback`。如果云端彻底没了：新开一台 → `deploy.sh cloud` → 用 desktop 的副本或备份恢复 `data/jobs.db` |
| 需要回到某一天的数据 | 用 desktop-wsl 上 `~/job-tracker/backups/jobs-YYYYMMDD.db` 恢复 |
