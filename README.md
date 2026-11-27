# AI 前沿资讯机器人

当前支持 RSS/Atom 增量采集、SQLite 存储、LLM 中文摘要与日报。博客 HTTP API 和定时任务安排在 M4。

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
