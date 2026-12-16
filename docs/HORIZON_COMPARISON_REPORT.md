# Horizon vs AI 订阅助手：对比与借鉴报告

> 调研对象：<https://github.com/Thysrael/Horizon>（main 分支，2026-11-10 最后 push）
> 调研日期：2026-11-10
> 方法：直接抓取仓库源码 / 文档 / 配置样例，逐模块与本项目 `app/` 对照
> 结论口径：只写可验证的代码事实，不做营销式评价

---

## 一、结论摘要（TL;DR）

1. **Horizon 不是"另一个订阅推送器"，而是一条"多源采集 → AI 评分 → 去重 → 富化 → 日报渲染"的批处理流水线。** 它的核心资产是 **Profile（内容域编辑策略）** 和 **两段式 AI（先评分、后富化）**，这两点是本项目当前最值得吸收的。
2. **本项目是"长跑服务 + 队列 + 交互式 Bot"**，在实时性、重试、状态机、Telegram 交互、Telegraph 分页、RAG 检索上明显强于 Horizon；Horizon 是单用户 CLI / 定时任务模型，没有队列、没有持久已读去重、没有交互式入口。
3. **最高性价比的 5 个借鉴点（P0）**：
   - Profile 化内容处理（match / analysis / enrichment 三份 Markdown + JSON 契约，改内容策略不用改代码）
   - 两段式 AI：先输出 `score(0-10) + reason + summary + tags`，再按"块"富化
   - 评分阈值过滤（每个内容域可配 threshold，只推高分内容）
   - 跨源 URL 去重 + 单次 AI 主题去重（同事件合并，保留最高分）
   - 摘要上限 + 分类配额（balanced digest，防止一个热点刷屏）
4. **第二梯队（P1）**：多 provider AI 客户端与能力探测、JSON 契约 + 一次修复重试、邮件订阅（IMAP 关键词）、Webhook 平台适配（飞书/DingTalk/Slack/Discord）、分阶段运行工件（可恢复/可回放）、把历史推送做成 `history_search` 工具。
5. **不要照搬**：纯文件存储、单用户 CLI 模型、每日全量重跑、无持久 seen 存储、219 文件/1.6 万行的分层复杂度。本项目 8.6k 行的服务化结构更适合当前场景。
6. **我们不应丢的优势**：Redis 队列 + 重试 + 状态机、Telegram 内联按钮、Telegraph 64KB 分页、音频转写、混合 RAG（BM25 + 向量 + source boost）、中文源适配（知乎/语鲸/Folo）。
7. **建议路线**：先做 P0（约 1-2 天可落地评分+去重+上限），再做 Profile 与两段式富化（3-5 天），最后做投递扩展与运行工件（约 1 周）。全部改造都应保留现有订阅 schema 的向后兼容。

---

## 二、Horizon 是什么

### 2.1 项目画像

| 项 | 值 |
|---|---|
| 定位 | 自建 AI 新闻雷达，生成中英双语每日简报 |
| 语言 / License | Python 3.11+ / MIT |
| 热度 | 13,275 stars，1,882 forks（2026-11-10） |
| 活跃度 | 2026-02-20 创建，2026-11-10 仍有 push |
| 代码规模 | 219 个文件，`src/` 约 100 个 Python 模块，~60 个测试文件 |
| 部署 | 本地 `uv run horizon` 或 Docker；用 GitHub Actions / cron 定时跑 |
| 存储 | 文件：`data/config.json`、`data/summaries/*.md`、`data/subscribers.json`、`data/mcp-runs/` |
| AI | 10 个 provider：Anthropic / OpenAI / OpenAI-ChatGPT / Azure / 阿里 / Gemini / 豆包 / MiniMax / DeepSeek / Ollama |
| 采集源 | 10 类：GitHub、Hacker News、RSS、Reddit、Telegram、Twitter/X、OpenBB、OSS Insight、GDELT、Google News |
| 投递 | Markdown 文件、GitHub Pages、邮件（SMTP 发送 + IMAP 订阅/退订）、Webhook（飞书/Lark、钉钉、Slack、Discord、通用）、微信（iLink Bot） |
| 扩展接口 | MCP Server（分阶段工具）+ Agent Skill（`npx skills add`） |

### 2.2 设计哲学（从代码里读出来的）

1. **内容策略是数据，不是代码。** 一个 Profile = 4 个文件：`profile.json` + `match.md` + `analysis.md` + `enrichment.md`。新增内容域不需要改 Python。
2. **LLM 只负责"内容"，排版交给代码。** 最终日报由 `DailySummarizer` 纯程序化渲染（`src/ai/summarizer.py`），没有"最后一次总结调用"。
3. **两段式 AI，职责分离。** 第一段 `ContentAnalyzer` 只做评分/摘要/标签；第二段 `ContentEnricher` 按块生成背景、影响、社区讨论，并允许调用工具。
4. **契约优先。** 每个 AI 阶段都有 Pydantic 输出模型，解析失败先修复一次，再失败降级为 `score=null`，不让整条流水线崩。
5. **可观测、可回放。** MCP 运行把 `raw/scored/filtered/enriched/summary` 分阶段落盘（`src/mcp/run_store.py`），下游阶段变更会自动失效上游产物。
6. **成本可控。** 并发、节流、token 统计、按 Profile 的阈值、摘要上限与分类配额，都是显式配置。

### 2.3 流水线（`src/orchestrator.py`）

```
fetch_all_sources(since)                 # 10 类源并发抓取
  → merge_cross_source_duplicates()      # URL 归一化后跨源合并
  → analyze_items()                      # 分类到 Profile → 0-10 评分
  → select_digest_items()                # 阈值 → 主题去重 → 分类配额 → 总量上限
  → enrich_items()                       # 工具规划（web_search / history_search）→ 分块生成
  → DailySummarizer.generate_summary()   # 纯代码渲染 Markdown
  → 投递：Pages / Email / Webhook / WeChat
```

---

## 三、两套系统的定位差异

| 维度 | 本项目（订阅助手） | Horizon |
|---|---|---|
| 形态 | 常驻 FastAPI 服务 + APScheduler + Telegram Bot | 一次性 CLI 批处理（cron / GitHub Actions） |
| 用户模型 | 多订阅、每订阅独立配置、可交互管理 | 单用户、一份 `config.json` |
| 触发 | 5 分钟轮询队列 + cron + 手动 trigger | 每天跑一次，抓最近 N 小时 |
| 状态 | Redis 队列 + 状态机 + 重试计数 | 无队列；运行即处理，失败靠重跑 |
| 去重 | RSS 按 item id（30 天）；Folo `unreadOnly` | 跨源 URL 去重 + 单次 AI 主题去重 |
| AI 角色 | 一次性生成"风格化摘要" | 评分/分类 → 富化 → 代码渲染 |
| 交互 | Telegram 内联按钮、`/subscribe` 五步向导 | CLI + 交互式 wizard + MCP/Agent |
| 内容形态 | 即时推送（Telegram + Telegraph 长文） | 每日聚合日报（Markdown 站点/邮件） |
| 扩展方式 | 新增 `fetch_*` 函数 / 新增 style preset（改代码） | 新增 Profile（改数据）/ 新增 scraper / extractor |
| 强项 | 实时、可靠、移动端交互、中文源 | 多源聚合、评分筛选、内容域策略、可移植 |

**一句话**：本项目解决"**把某一路内容稳定、及时地推给你**"；Horizon 解决"**从十路内容里挑出今天最值得读的几条，并写清楚为什么**"。二者可以互补，而不是替代。

---

## 四、架构逐项对照

### 4.1 数据模型

| 本项目 | Horizon |
|---|---|
| `Subscription` dataclass（22 字段）：type/status/config/cron/ai_style/retry…（`app/models/subscription.py`） | `ContentItem`（统一内容项，`id = {source}:{subtype}:{native_id}`）+ `ProcessingResult`（classification / analysis / artifacts）（`src/models.py`） |
| 订阅即"一条内容管道"，一个订阅对应一个源 | 内容项是一等公民，Profile 决定"怎么处理"，源只负责"产出内容项" |
| 无评分字段、无内容域字段 | `ContentAnalysis(score, reason, summary, tags)`；`ContentArtifact(language, title, blocks, sources)` |

**差距**：Horizon 的模型把"内容"和"处理结果"解耦，因此可以复用同一批内容做多语言、多 Profile、多投递；我们的模型把"源 + 风格 + 投递"耦合在一个订阅里，扩展时要改枚举和分支。

### 4.2 内容采集

| 本项目 | Horizon |
|---|---|
| 8 类：知乎热榜、Folo、RSS、语鲸、天气、股票、提醒、监控/自定义（`app/services/content_fetcher.py`） | 10 类：GitHub、HN、RSS、Reddit、Telegram、Twitter、OpenBB、OSS Insight、GDELT、Google News（`src/scrapers/`） |
| RSS 用 `feedparser`，可选 RSSHub 路由 | RSS 额外支持全文抽取：`trafilatura`（默认）/ Firecrawl / Outcrawl（`src/extractors/`） |
| 无统一内容项结构，各 `fetch_*` 返回自定义 dict | 统一 `ContentItem`，便于下游通用处理 |
| 中文源适配强（知乎、语鲸、Folo 的认证/分页/图片修复） | 国际源覆盖广，中文源只有 Telegram 频道 + RSS |

**可借鉴**：全文抽取（trafilatura）用于 RSS/新闻；统一内容项结构；抓取失败的分级报告（`FetchReport`：success / empty / partial_failure / failure）。

### 4.3 AI 处理

| 本项目 | Horizon |
|---|---|
| 单段：`generate_notification_content()` 一次调用生成整段摘要（`app/services/ai_service.py`） | 两段：`ContentAnalyzer` 评分 → `ContentEnricher` 分块富化 |
| 8 个中文风格 + 4 个英文风格 preset（concise/normal/detailed/humorous） | 4 个内置 Profile（tech-news / tech-blog / finance-news / ai-creator），每个自带评分 rubric 与输出块 |
| 单一 provider（Ollama），有 `/api/generate` 回退 | 10 provider + `provider_chain` 回退 + 能力探测（temperature / max_tokens 不支持时自动降级） |
| 无 JSON 契约、无修复重试 | Pydantic 契约 + 解析失败修复一次 + `score=null` 降级（`src/ai/analyzer.py`、`src/ai/enricher.py`） |
| 无 token 统计 | 按 provider 统计 input/output tokens（`src/ai/tokens.py`） |

**关键洞察**：Horizon 的"评分"和"写作"分开，是为了让**筛选**独立于**生成**。我们目前是"抓什么写什么"，没有"这条值不值得推"的判断层。

### 4.4 去重与排序

| 能力 | 本项目 | Horizon |
|---|---|---|
| 单源去重 | RSS：Redis `subscription:{id}:rss_seen`（30 天）；Folo：`unreadOnly` | 无持久 seen 存储（依赖时间窗 + 单次运行内去重） |
| 跨源 URL 去重 | 无 | `merge_cross_source_duplicates()`：URL 归一化（去 `utm_*`/`fbclid` 等跟踪参数、统一端口/路径尾斜杠），保留内容最丰富的一条，合并 metadata 与正文（`src/orchestrator.py`） |
| 主题去重 | 无 | `merge_topic_duplicates()`：一次 AI 调用返回重复组，并查集合并，保留最高分，合并正文/评论（`src/orchestrator.py` + `src/ai/prompting/deduplication.py`） |
| 排序/筛选 | 无（按抓取顺序） | Profile 阈值（0-10）+ 分类配额 + 总量上限（`select_digest_items()`） |

**注意**：Horizon 在"持久已读去重"上其实弱于我们——它的 `StorageManager` 只存 config/summaries/subscribers，没有 seen-items 库；同一条内容在 24h 窗口内多次运行可能被重复分析。我们应保留并扩展自己的 seen 机制，而不是替换掉。

### 4.5 存储

| 本项目 | Horizon |
|---|---|
| Redis：`subscription:{id}:data`（永久）、`subscription:ids`、`cron_subscriptions`、两个队列、history（90 天）、AI 缓存、Folo 分页状态 | 文件：`config.json`、`summaries/horizon-YYYY-MM-DD-{lang}.md`、`subscribers.json`、`mcp-runs/<run_id>/{raw,scored,filtered,enriched}_items.json + summary-*.md` |
| 适合并发、多订阅、TTL 管理 | 适合单用户、可 diff、可版本化、可被 Agent 读取 |
| 无"运行快照" | 分阶段工件 + 下游失效（`RunStore.invalidate_after()`） |

**可借鉴**：把每次处理的中间态落盘/落 Redis（raw → scored → filtered → enriched → rendered），便于回放、对比、排障。我们已有 history，但缺"处理中间态"。

### 4.6 调度

| 本项目 | Horizon |
|---|---|
| APScheduler 5 个 job：check_subscriptions（5m）、send_notifications（5m）、monitor_queues（5m）、check_cron_triggers（1m）、check_lingowhale_token（24h）（`app/core/scheduler.py`） | 外部 cron / GitHub Actions 每天跑一次；`--hours N` 控制时间窗 |
| 队列 + 重试（MAX_RETRY_COUNT=3）+ 卡死恢复（processing > 10min） | 无队列、无重试；失败整轮重跑 |
| 实时性更好 | 成本更低、部署更简单 |

**结论**：调度模型不要换。我们可以在现有 job 里插入"评分/去重/富化"阶段，而不是改成批处理。

### 4.7 投递

| 本项目 | Horizon |
|---|---|
| Telegram（HTML + 内联键盘）+ Telegraph 长文（64KB 分页、图片修复、音频页） | Markdown 文件、GitHub Pages 静态站、邮件（SMTP + IMAP 订阅关键词）、Webhook（飞书卡片/钉钉/Slack/Discord/通用）、微信 |
| Webhook 已实现（通用 JSON）；Email/SMS 是 stub（`notification_service.py` 返回"尚未实现"） | 邮件订阅闭环：收件箱搜 `SUBSCRIBE`/`UNSUBSCRIBE` 主题，自动增删订阅者并回信（`src/services/email.py`） |
| 无平台化 Webhook 适配 | `src/services/webhook.py` 内置飞书 Card 2.0、钉钉、Slack、Discord 渲染 |

**可借鉴**：邮件订阅闭环（零前端、零账号体系）；Webhook 平台适配层（把"通用 JSON"升级为"平台原生卡片"）。

### 4.8 交互与扩展

| 本项目 | Horizon |
|---|---|
| Telegram 命令 + 内联按钮 + 五步 `/subscribe` 会话 | CLI + `horizon-wizard` 交互式配置 + MCP Server + Agent Skill |
| 扩展要改 Python（新增 type 分支、新增 fetch 函数、新增 preset） | 新增 Profile 只改数据；新增 scraper/extractor 走注册表；MCP 暴露分阶段工具 |
| 面向"人"的移动端体验好 | 面向"Agent/开发者"的自动化体验好 |

**可借鉴**：MCP 化。把"创建订阅/触发/查询历史/问 RAG"暴露为 MCP 工具，让 Claude/Cursor 等直接操作我们的助手。成本中等，但对"AI 原生"定位加分很大。

### 4.9 可观测性与测试

| 本项目 | Horizon |
|---|---|
| 健康检查 5 个端点、队列监控 job、结构化日志 | Rich 终端进度、`FetchReport` 分级、token 统计、run artifacts、MCP metrics |
| 7 个测试文件（display/subscriptions/content_fetcher/rss/ai/audio） | ~60 个测试文件：契约、抓取器、抽取器、去重、Profile、投递、MCP、配置 |
| 无 prompt 契约测试 | `test_prompting.py`、`test_analyzer.py`、`test_enricher.py`、`test_topic_dedup.py` 等 |

**可借鉴**：为"AI 输出契约"和"去重/筛选"补测试，而不是只测 API CRUD。

---

## 五、值得借鉴的点（按优先级）

### P0-1. Profile 化：把"内容域策略"从代码里拿出来

**Horizon 做法**
- `profiles/<id>/` 四个文件：`profile.json`（契约）、`match.md`（路由规则）、`analysis.md`（评分 rubric）、`enrichment.md`（输出块写作规则）。
- `ProfileRegistry.load()` 启动时校验：ID 唯一、prompt 路径不能逃逸目录、block ID 唯一、最多一个 primary block（`src/processing/profiles.py`）。
- 源可以显式指定 `profile`，也可以 `"auto"` 让 AI 在候选 Profile 里选（`src/ai/classifier.py`）。

**我们现状**
- 内容域 = `SubscriptionType` 枚举（news/folo/rss/lingowhale/weather/stock/reminder…），写作风格 = `ai_style` preset，两者都硬编码在 `app/services/ai_service.py`。
- 新增一个内容域要改：枚举、schema、`subscription_service` 分支、`ai_service` prompt、Telegram 类型映射、测试。

**落地方案**
1. 新建 `app/profiles/`（或项目根 `profiles/`），先落 4 个：`news`、`rss`、`folo`、`lingowhale`，结构与 Horizon 对齐（json + match.md + analysis.md + enrichment.md）。
2. `Subscription.config` 增加 `profile` 字段（默认按 `type` 映射），`from_dict` 给默认值，保证旧数据兼容。
3. `ai_service` 从"读 preset"改为"读 profile 的 analysis/enrichment prompt"；`ai_style` 保留为"语气修饰"（concise/normal/detailed/humorous），两者正交。
4. 先不做 AI 自动匹配（`auto`），用"类型 → profile"的静态映射即可；等 Profile 稳定后再加 classifier。

**成本/风险**：中等（1-2 天）。风险是 prompt 变长，deepseek-r1:14b 可能注意力分散；建议 Profile 的 analysis prompt 控制在 500 字以内，enrichment 按块拆分调用。

---

### P0-2. 两段式 AI：先评分，再富化

**Horizon 做法**
- 第一段 `ContentAnalyzer._analyze_item()`：输入标题 + 正文采样 + 评论/互动元数据，输出 `{score, reason, summary, tags}`；`analysis.md` 定义 0-10 rubric。
- 第二段 `ContentEnricher._enrich_item()`：按 `enrichment.blocks` 逐块生成（summary/background/impact/community_discussion），可选 `web_search` / `history_search`，并校验 `source_refs` 必须来自工具结果。
- 评分失败不阻塞：`score=null` + `reason="Analysis failed"`，继续走富化。

**我们现状**
- `generate_notification_content()` 一次调用生成整段中文/英文摘要，没有"重要性判断"，也没有"背景/影响/讨论"的结构化块。

**落地方案**
1. 在 `app/services/ai_service.py` 新增 `analyze_content(items, profile) -> {score, reason, summary, tags}`，用 profile 的 `analysis.md` 作为 system prompt，要求 JSON 输出。
2. 新增 `enrich_content(item, profile, blocks) -> {title, blocks[]}`，先支持 3 个块：`summary`（必有）、`background`（可选）、`impact`（可选）；`community_discussion` 需要评论数据，RSS/知乎可先跳过。
3. 在 `subscription_service` 的抓取之后插入：`analyze → filter by threshold → enrich`；reminder/weather/stock 这类确定性内容跳过评分，直接渲染。
4. 渲染层（`notification_service`）从"消费一段文本"改为"消费 blocks"，Telegraph 页按块渲染。

**成本/风险**：AI 调用次数从 1 次/订阅变成 1 次/条 + 1 次/条（富化）。建议：
- 先用"评分一次、只对 Top N 条富化"控制成本；
- `enrichment_concurrency` 默认 1，避免 Ollama 被打爆；
- 保留"单段摘要"作为 fallback，Profile 未配置时走旧路径。

---

### P0-3. 评分阈值过滤

**Horizon 做法**
- `processing.profile_settings.<profile>.threshold`（0-10），`score >= threshold` 才进入日报；`null` 表示不过滤。
- 阈值是"运行时偏好"，不写进 Profile 文件，便于不同用户/不同源调参。

**我们现状**
- 没有评分，也没有阈值；抓多少推多少（受 `limit` 控制）。

**落地方案**
1. `Subscription.config` 增加 `score_threshold`（默认 `null` = 不过滤），API schema 同步。
2. `subscription_service` 在评分后过滤；若全部被过滤，发送"今日无高分内容"的轻量提示（可选，默认关闭，避免噪音）。
3. Telegram `/subscribe` 流程增加一步"重要性阈值"（可选，默认 7.0 或 null），或只在 API 层暴露，先不改 Bot 流程。

**成本/风险**：低（半天）。风险是阈值过高导致"没内容可推"，需要默认 `null` + 日志记录被过滤数量。

---

### P0-4. 跨源 URL 去重 + 主题去重

**Horizon 做法**
- URL 去重：`_deduplication_url_key()` 归一化 scheme/host/port/path/query，剔除 `utm_*`、`fbclid`、`gclid` 等；同一 URL 保留 `len(content)` 最大的一条，合并 metadata 与正文（`src/orchestrator.py`）。
- 主题去重：把所有条目的 `title + tags + summary` 拼成一次 prompt，返回 `{"duplicates": [[primary_idx, dup_idx, ...]]}`；用并查集合并，保留最高分，合并正文/评论（`src/ai/prompting/deduplication.py`）。
- 失败降级：AI 调用失败或解析失败 → 原样返回，不阻塞。

**我们现状**
- 单订阅内 RSS 按 id 去重；Folo 靠 `unreadOnly`；没有跨源、没有主题级去重。
- 当同一事件同时出现在知乎/Folo/RSS 时，会推多条。

**落地方案**
1. 新增 `app/services/dedup_service.py`：
   - `normalize_url(url)`：复用 Horizon 的规则（去跟踪参数、统一尾斜杠/端口）。
   - `dedup_by_url(items)`：同 URL 合并，保留正文最长的一条。
   - `dedup_by_topic(items, ai_service)`：一次 AI 调用，输入 `id + title + summary`，输出重复组；并查集合并；失败返回原列表。
2. 在 `subscription_service` 的抓取之后、评分之前调用（先 URL 后主题）。
3. 只在"聚合型"订阅启用（news/rss/folo/lingowhale），reminder/stock 不启用。

**成本/风险**：低-中（1 天）。主题去重多一次 AI 调用；条目少（<3）时直接跳过。注意 prompt 里要强调"同一产品不同事件不算重复"，否则容易误合并。

---

### P0-5. 摘要上限 + 分类配额（balanced digest）

**Horizon 做法**
- `digest.max_items` 控制总量；`digest.category_groups` 按 `category` 分组限额（如 ai=5、finance=5、other=3）；在阈值过滤和主题去重之后、富化之前执行（`src/orchestrator.py` 的 `select_digest_items()`）。
- `digest.profile_order` 控制日报章节顺序。

**我们现状**
- 只有每个源的 `limit`，没有跨源总量上限，也没有"防止一个热点刷屏"的机制。

**落地方案**
1. `Subscription.config` 增加 `max_items`（默认沿用现有 limit）与 `category_limits`（可选 dict）。
2. 在去重后按 `score` 降序截断；若配置了分类配额，按 `metadata.category` 分组限额。
3. Telegram 消息里显示"从 N 条中筛选出 M 条"，让用户感知过滤。

**成本/风险**：低（半天）。需要给条目补 `category` 字段（可从订阅 config 或源类型推导）。

---

### P1-1. 多 provider AI 客户端 + 能力探测 + JSON 契约

**Horizon 做法**
- `AIClient` 抽象 + `AnthropicClient` / `OpenAIClient` / `AzureOpenAIClient` / Gemini / Ollama（`src/ai/client.py`）。
- 能力探测：模型不支持 `temperature` 或 `max_tokens` 时，捕获 400/422，自动切换参数重试一次（`_is_temperature_unsupported` / `_is_token_limit_unsupported`）。
- `provider_chain` 支持链式回退；`AIProviderUnavailableError` 不重试，其他异常 `tenacity` 指数退避重试 3 次。
- JSON 契约：Pydantic 校验；失败时把校验错误拼回 prompt 再请求一次；再失败降级。

**我们现状**
- 只有 Ollama（OpenAI 兼容 + `/api/generate` 回退），异常处理比较粗；AI 输出靠字符串裁剪，没有 schema 校验。

**落地方案**
1. 抽出 `app/services/ai/base.py`（`AIProvider` 协议）与 `ollama.py`、`openai_compat.py`；`AIService` 变成门面，保留现有方法签名。
2. 增加 `complete_json(system, user, schema)`：Pydantic 校验 + 一次修复 + 失败返回 `None`。
3. 增加 provider 配置（`AI_PROVIDER`、`AI_PROVIDER_CHAIN`），先支持 Ollama / OpenAI 兼容 / DeepSeek，避免一次性铺 10 家。
4. 增加 token 统计（按 provider 累加，写日志/健康检查）。

**成本/风险**：中（2-3 天）。风险是抽象过度；建议先只做"Ollama + OpenAI 兼容"两家，接口稳定后再扩。

---

### P1-2. 投递扩展：邮件订阅 + Webhook 平台适配

**Horizon 做法**
- 邮件：IMAP 搜 `SUBSCRIBE` / `UNSUBSCRIBE` 主题 → 增删 `subscribers.json` → 回信确认；SMTP 发送 HTML 日报（`src/services/email.py`）。
- Webhook：`platform` 字段（generic / feishu / lark / dingtalk / slack / discord），内置飞书 Card 2.0 折叠面板、Markdown 清洗、`#{key}` 占位符模板（`src/services/webhook.py`）。

**我们现状**
- `_send_email_notification` / `_send_sms_notification` 直接返回"尚未实现"；Webhook 只发通用 JSON。

**落地方案**
1. 邮件：新增 `app/services/email_service.py`，用 `smtplib` + `imaplib`；订阅者列表放 Redis set（`email_subscribers`），支持 `SUBSCRIBE`/`UNSUBSCRIBE` 关键词轮询（可挂在现有 1 分钟 job 上）。
2. Webhook：在 `notification_service` 增加 `format_webhook_payload(platform, ...)`，先支持 `generic` + `feishu` + `slack` 三种；模板用 `#{key}` 占位符，避免为每个平台写死代码。
3. 配置项：`EMAIL_*`、`WEBHOOK_PLATFORM`，全部可选，默认关闭。

**成本/风险**：中（2 天）。邮件需要处理 TLS/端口（465 vs STARTTLS）、发件频率限制；Webhook 需要防 SSRF（见 P1-5）。

---

### P1-3. 分阶段运行工件（可恢复 / 可回放 / 可排障）

**Horizon 做法**
- `RunStore` 把 `raw_items.json` → `scored_items.json` → `filtered_items.json` → `enriched_items.json` → `summary-<lang>.md` 分阶段落盘；保存上游阶段时自动删除下游产物与相关 meta（`src/mcp/run_store.py`）。
- MCP 工具可以"从任意阶段继续跑"，不必每次从头抓取。

**我们现状**
- 只有最终 history；中间态（抓到的原始 items、评分、过滤结果）不落盘，排障只能看日志。

**落地方案**
1. Redis 增加 `run:{run_id}:stage:{stage}`（JSON，TTL 7 天）或写 `data/runs/{run_id}/` 文件。
2. `subscription_service.process_subscription()` 每个阶段结束写一次快照；失败时保留现场。
3. 增加 `GET /api/v1/runs/{id}` 与 `/runs/{id}/stage/{stage}` 只读接口（可选）。
4. 先只记录 `raw` 与 `filtered` 两个阶段，避免存储膨胀。

**成本/风险**：低-中（1-2 天）。注意 Redis 内存；用 TTL + 只保留最近 N 次。

---

### P1-4. 把历史推送做成 `history_search` 工具

**Horizon 做法**
- `HistorySearchTool` 对 `summaries/horizon-*.md` 做本地 BM25（标题加权、中文 bigram），返回最多 3 条带日期的候选，作为富化阶段的"背景"证据（`src/processing/history.py`）。
- 关键约束：只索引"主摘要"，不索引背景/评论/参考链接；排除当前 URL；最多一次查询。

**我们现状**
- 已有 `rag_service`（BM25 + 向量 + source boost），但只通过 `/api/v1/rag/query` 暴露给用户，**没有作为生成阶段的工具**。

**落地方案**
1. 把 `rag_service.search()` 包装成 `history_search(query, days)` 工具，供 `enrich_content()` 在 `background` 块调用。
2. 结果注入 prompt 时带 `history_id + date + title + 摘要前 500 字`，要求模型引用 `history_id`。
3. 限制：每个条目最多 1 次查询、最多 3 条结果、排除当前 URL。

**成本/风险**：低（半天-1 天）。我们已有检索能力，主要是"接线"和 prompt 约束。

---

### P1-5. 配置与安全基础设施

**Horizon 做法**
- 配置里的任意字符串支持 `${VAR}` 展开，密钥不落 JSON（`src/storage/manager.py`）。
- 原子写（`_atomic_write_text`）、输出路径逃逸检查（`safe_output_path`）。
- URL 安全校验（`src/url_security.py`）：限制 scheme/host，防 SSRF；Webhook 日志脱敏（`redact_url` / `redact_headers`）。

**我们现状**
- `.env` + Pydantic Settings；没有 `${VAR}` 展开，没有 SSRF 防护，Webhook URL 直接请求。

**落地方案**
1. Webhook 请求前校验 scheme 必须是 http/https，拒绝内网/回环地址（可用 `ipaddress` 判断），日志脱敏 query。
2. 配置读取支持 `${VAR}`（可选，优先级低）。
3. 文件输出（如果做 run artifacts）统一走"根目录 + 相对路径"校验。

**成本/风险**：低（半天）。SSRF 校验是实打实的安全收益，建议优先做。

---

### P2-1. MCP Server + Agent Skill

**Horizon 做法**
- `src/mcp/` 把流水线拆成 `hz_fetch_items` / `hz_score_items` / `hz_filter_items` / `hz_enrich_items` / `hz_generate_summary` / `hz_run_pipeline` 等工具，复用主代码，不重写业务逻辑（`src/mcp/README.md`）。
- `skills/horizon/SKILL.md` 教 Agent 安装、配置、排障、扩展。

**我们现状**
- 只有 REST API + Telegram Bot；没有 MCP。

**落地方案**
1. 新增 `app/mcp/server.py`，先暴露 4 个工具：`list_subscriptions`、`create_subscription`、`trigger_subscription`、`rag_query`。
2. 直接调用现有 service/API 层，不复制逻辑。
3. 用 `mcp` Python SDK（stdio），单独入口 `python -m app.mcp`。

**成本/风险**：中（2-3 天）。收益是"AI 原生"集成；如果当前没有 Agent 使用场景，可以延后。

---

### P2-2. 静态站点 / 多语言日报输出

**Horizon 做法**
- 每天把 Markdown 复制到 `docs/_posts/` 并加 Jekyll front matter，GitHub Pages 自动发布；支持多语言（`ai.languages`）。
- `DailySummarizer` 纯代码渲染，含目录、评分、分节、来源/标签/参考链接。

**我们现状**
- 只有 Telegram + Telegraph；没有"可浏览的日报站点"。

**落地方案**
1. 复用 history 数据，生成 `docs/daily/YYYY-MM-DD.md`；用简单静态生成（或 GitHub Pages + Jekyll）。
2. 先做中文单语言，验证排版后再加英文。
3. 可选：把 Telegraph 页链接聚合到日报。

**成本/风险**：中（2 天）。需要决定托管方式（GitHub Pages / 自有服务器）。

---

### P2-3. 测试体系：契约测试 + 去重/筛选测试

**Horizon 做法**
- ~60 个测试文件，覆盖 prompt 契约、analyzer/enricher 校验、topic dedup、跨源去重、各 scraper、extractor、webhook、email、MCP、配置校验。

**我们现状**
- 7 个测试文件，主要是 API/display/fetcher。

**落地方案**
1. 新增 `tests/test_scoring.py`（rubric 输出解析、阈值过滤、null 降级）。
2. 新增 `tests/test_dedup.py`（URL 归一化、跟踪参数、跨源合并、主题去重失败降级）。
3. 新增 `tests/test_profiles.py`（Profile 加载、路径逃逸、block 校验）。
4. 用固定 JSON fixture 测 AI 契约，不依赖真实模型。

**成本/风险**：低-中（1-2 天）。收益是改造时不回归。

---

### P2-4. 交互式配置向导 / 预设

**Horizon 做法**
- `horizon-wizard`：问兴趣关键词 → 自动生成 `config.json`；`data/presets.json` 提供预设源组合。
- Agent Skill 也能代跑向导。

**我们现状**
- Telegram `/subscribe` 五步会话已经不错；但没有"兴趣 → 推荐源/Profile"的预设。

**落地方案**
1. 增加 `app/presets.py`：把常见组合（AI 资讯、财经、技术博客、中文科技）固化为 preset。
2. `/subscribe` 增加"从预设开始"选项，减少 5 步输入。
3. API 增加 `POST /subscriptions/from-preset`。

**成本/风险**：低（1 天）。纯体验优化。

---

## 六、不建议照搬的部分

| Horizon 做法 | 为什么不适用 |
|---|---|
| 纯文件存储（config/summaries/subscribers） | 我们是多订阅、并发、带队列的服务；Redis 的原子性、TTL、队列语义更合适 |
| 单用户 CLI 模型 | 我们的核心入口是 Telegram Bot + REST API，用户/订阅是多实例的 |
| 每天全量重跑 | 我们 5 分钟轮询 + cron + 手动触发，实时性更好；全量重跑会重复分析 |
| 无持久 seen 存储 | 这是我们比 Horizon 强的地方（RSS 30 天 seen），应扩展到其他源，而不是放弃 |
| 两段式 AI 全量启用 | 本地 14B 模型下，每条 2 次调用会显著增加延迟；应"评分全量、富化 Top N" |
| 219 文件 / 1.6 万行的分层 | 我们 8.6k 行服务化结构更紧凑；按需引入 `profiles/`、`dedup`、`ai/base` 即可，不必复制整个分层 |
| 10 个 provider 一次铺开 | 维护成本高；先做 Ollama + OpenAI 兼容 + DeepSeek 三家 |
| 用 LLM 做最终排版 | 我们已有程序化 Telegram/Telegraph 渲染；LLM 只负责内容块，排版交给代码（这点 Horizon 做对了，我们也要坚持） |

---

## 七、我们不应丢掉的相对优势

1. **队列 + 重试 + 状态机**：`pending/processing/completed/retrying/failed`，卡死 10 分钟自动恢复（`scheduler._recover_stale_processing`）。Horizon 没有。
2. **Telegram 交互**：内联按钮改风格、翻页、撤销已读；`/subscribe` 五步向导；`/list`、`/status`、`/history`、`/rag`、`/health`。
3. **Telegraph 长文**：64KB 二分压缩分页、图片失效修复、音频摘要页、语鲸主题分组。
4. **音频转写**：faster-whisper GPU + 7 天缓存 + 双语词汇表。
5. **混合 RAG**：BM25 + 向量（0.7/0.3）+ source boost（知乎/语鲸/Folo +0.10）+ 阈值过滤。Horizon 只有本地 BM25 history search。
6. **中文源深度适配**：知乎热榜、语鲸（三 token 认证 + 分页 + 详情展平）、Folo（view 归一化 + 图片修复 + 未读撤销）。
7. **持久化可靠性**：订阅数据永久保存（TTL=-1）、history 90 天、AI 缓存到当日 24 点。

---

## 八、落地路线图

### Phase 1（1-2 天）：低成本高收益
- [ ] `app/services/dedup_service.py`：URL 归一化 + 跨源合并（P0-4 前半）
- [ ] `ai_service.analyze_content()`：0-10 评分 + JSON 契约 + 一次修复（P0-2 前半、P0-3）
- [ ] `Subscription.config` 增加 `score_threshold` / `max_items`，`from_dict` 默认值兼容
- [ ] `subscription_service` 插入 `dedup → analyze → filter → 截断`
- [ ] 测试：`test_dedup.py`、`test_scoring.py`
- **验证**：同一事件在知乎 + RSS 同时出现时只推一条；低分内容被过滤；旧订阅不报错

### Phase 2（3-5 天）：Profile 与两段式富化
- [ ] `profiles/{news,rss,folo,lingowhale}/` 四件套
- [ ] `ProfileRegistry`（加载/校验/路径逃逸）
- [ ] `ai_service.enrich_content()`：summary/background/impact 三块
- [ ] `notification_service` 按块渲染 Telegram/Telegraph
- [ ] 主题去重（单次 AI 调用 + 并查集）（P0-4 后半）
- [ ] 测试：`test_profiles.py`、`test_enricher.py`
- **验证**：改 `profiles/news/analysis.md` 的 rubric 不需要改 Python；富化块能正确渲染

### Phase 3（约 1 周）：投递与可靠性
- [ ] `ai/base.py` + Ollama/OpenAI 兼容/DeepSeek（P1-1）
- [ ] `email_service.py`：SMTP 发送 + IMAP `SUBSCRIBE`/`UNSUBSCRIBE`（P1-2）
- [ ] Webhook 平台适配：generic/feishu/slack（P1-2）
- [ ] Webhook SSRF 校验 + 日志脱敏（P1-5）
- [ ] `run:{id}:stage:*` 中间态快照（P1-3）
- [ ] `history_search` 工具接入富化（P1-4）
- **验证**：邮件订阅闭环可用；Webhook 飞书卡片可渲染；失败运行可回放

### Phase 4（可选）：Agent 化与站点
- [ ] MCP Server 4 个工具（P2-1）
- [ ] 静态日报站点（P2-2）
- [ ] 预设向导（P2-4）

---

## 九、附录

### 9.1 Horizon 关键文件索引

| 主题 | 文件 |
|---|---|
| 主编排 / 去重 / 筛选 | `src/orchestrator.py` |
| 数据模型 | `src/models.py` |
| Profile 加载与校验 | `src/processing/profiles.py` |
| Profile 示例 | `profiles/tech-news/{profile.json,match.md,analysis.md,enrichment.md}` |
| 分类（AI 匹配 Profile） | `src/ai/classifier.py` |
| 评分 | `src/ai/analyzer.py` |
| 富化（块 + 工具） | `src/ai/enricher.py` |
| 工具注册（web/history） | `src/processing/tools.py`、`src/processing/history.py` |
| AI 客户端 / 能力探测 | `src/ai/client.py` |
| 主题去重 prompt | `src/ai/prompting/deduplication.py` |
| 日报渲染 | `src/ai/summarizer.py` |
| 文件存储 / `${VAR}` / 原子写 | `src/storage/manager.py` |
| 运行工件 | `src/mcp/run_store.py` |
| Webhook 平台适配 | `src/services/webhook.py` |
| 邮件订阅 | `src/services/email.py` |
| 文档 | `docs/scoring.md`、`docs/profiles.md`、`docs/configuration.md` |

### 9.2 本项目改造清单（对应文件）

| 改造 | 文件 |
|---|---|
| 新增 profile 字段 / 阈值 / 上限 | `app/models/subscription.py`、`app/schemas/subscription.py`、`app/api/subscriptions.py` |
| 评分 / 富化 | `app/services/ai_service.py`（或拆 `app/services/ai/`） |
| 去重 | 新增 `app/services/dedup_service.py` |
| 流水线插入 | `app/services/subscription_service.py` |
| 渲染块 | `app/services/notification_service.py` |
| 中间态 | `app/core/redis_client.py`、`app/core/scheduler.py` |
| 邮件 / Webhook 适配 | 新增 `app/services/email_service.py`、`notification_service.py` |
| 历史检索工具 | `app/services/rag_service.py` |
| MCP（可选） | 新增 `app/mcp/` |
| 测试 | `tests/test_scoring.py`、`test_dedup.py`、`test_profiles.py`、`test_enricher.py` |

### 9.3 参考链接

- 仓库：<https://github.com/Thysrael/Horizon>
- 在线 Demo：<https://thysrael.github.io/Horizon/>
- 配置文档：<https://thysrael.github.io/Horizon/configuration>
- 评分文档：`docs/scoring.md`
- Profile 文档：`docs/profiles.md`
- MCP：`src/mcp/README.md`

---

## 十、一句话总结

**Horizon 值得学的不是它的 219 个文件，而是它的三句话：内容策略应该是数据（Profile）、重要性和写作应该分开（两段式 AI）、排版应该交给代码（纯程序化渲染）。** 把这三件事以最小改动接进我们现有的"Redis + 队列 + Telegram + Telegraph + RAG"骨架里，就能在不牺牲实时性和可靠性的前提下，把"抓什么推什么"升级为"只推今天最值得读的"。
