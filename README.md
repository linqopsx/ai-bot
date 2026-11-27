# AI 前沿资讯机器人

支持 RSS/Atom 增量采集、SQLite 存储、LLM 中文摘要与日报，并通过 FastAPI 和聚合 RSS 向博客提供已发布的资讯。

在项目根目录用 PowerShell 运行（Python 3.11 或更高版本）：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test]"
Copy-Item .env.example .env
.\.venv\Scripts\python -m ai_news_bot.cli init-db
.\.venv\Scripts\python -m pytest -v
```

默认数据库位于 `data/news.db`，重复初始化会保留已有数据。信息源位于 `config/sources.yaml`，每个源使用唯一 ID。环境变量优先于 `.env`。

RSS 抓取沿用同一组代理、超时和 User-Agent 设置。对启用 `fetch_full_text` 的信息源，仅为去重后且纯文本摘要短于 `MIN_SUMMARY_LENGTH_FOR_FULLTEXT` 的条目请求原文。正文提取失败时保留 RSS 摘要。

采集可以直接运行。加工前，在 `.env` 中设置 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`，并使用支持 Chat Completions JSON 模式的模型。

```powershell
.\.venv\Scripts\ai-news-bot fetch
.\.venv\Scripts\ai-news-bot process
.\.venv\Scripts\ai-news-bot run
.\.venv\Scripts\ai-news-bot digest
.\.venv\Scripts\ai-news-bot digest --date 2026-11-27
```

`run` 依次采集并加工。加工统计中的 `processed` 包含成功生成摘要的所有条目，`skipped` 统计其中未发布的条目。仅 AI 相关的 P0 和 P1 文章进入发布与日报。

`digest` 默认汇总最近 24 小时，并以 `TIMEZONE` 的当前日期保存。指定 `--date` 时按该时区的自然日查询。同一日期重复生成会更新已有日报。

## 启动 HTTP API

在 `.env` 中用逗号分隔配置 `CORS_ALLOW_ORIGINS`，例如 `http://localhost:3000,https://yourblog.example.com`。每项填写博客前端的来源地址。聚合 RSS 的站点名称和链接分别由 `SITE_TITLE` 和 `SITE_LINK` 设置。

首次本地联调可将 `ENABLE_SCHEDULER=false`。启用后，服务每隔 `FETCH_INTERVAL_MINUTES` 检查一次信息源，按分钟判断各源是否达到 `interval_minutes`，再采集并处理待加工文章。日报在 `TIMEZONE` 的 `DIGEST_CRON_HOUR` 和 `DIGEST_CRON_MINUTE` 生成。部署时只在一个服务进程启用内置调度器。

```powershell
.\.venv\Scripts\ai-news-bot serve
```

启动后可打开 [API 文档](http://localhost:8000/docs)。默认监听端口为 `8000`，可用 `API_HOST` 和 `API_PORT` 调整监听地址。

| 公开接口 | 用途 |
| --- | --- |
| `GET /api/v1/articles` | 分页查看已发布文章，支持 `priority`、`category`、`region`、`tag`、`q` 和 `since` |
| `GET /api/v1/articles/{id}` | 查看已发布文章详情 |
| `GET /api/v1/digests/latest` | 查看最新日报及其文章 |
| `GET /api/v1/digests` | 分页查看日报 |
| `GET /api/v1/meta/filters` | 获取标签计数、源计数与筛选选项 |
| `GET /api/v1/feed.xml` | 订阅最新的 30 篇已发布文章 |

博客前端可以直接请求公开接口。

```javascript
const base = "https://news.yourblog.example.com/api/v1";
const params = new URLSearchParams({ page: "1", page_size: "10", priority: "P0,P1" });
const response = await fetch(`${base}/articles?${params}`);
if (!response.ok) throw new Error(`获取资讯失败（${response.status}）`);
const { items, total } = await response.json();
```

## 管理接口

在 `.env` 中设置自己的 `ADMIN_API_KEY`，通过 `X-API-Key` 请求头从管理脚本发起请求。缺少或填错密钥时返回 `401`。

- `POST /api/v1/admin/run-pipeline` 可传 JSON `{"source_ids":["openai-blog"]}`，也可重复传 `source_ids` 查询参数。返回新增条目数、成功加工数，以及采集源失败数与加工条目失败数之和。
- `POST /api/v1/admin/generate-digest` 可传 `date=2026-11-27` 查询参数或 JSON `{"date":"2026-11-27"}`。没有已发布文章时返回 `null`。
- `GET /api/v1/admin/sources-health` 返回配置中的全部信息源、最近采集时间、成功时间和失败记录。
