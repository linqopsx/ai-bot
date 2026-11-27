# AI 前沿资讯机器人

项目按 M1–M4 开发。M1 提供配置读取、结构化日志与 SQLite 存储。M2 增加 RSS/Atom 条件请求、URL 去重和正文补抓。入库流水线与命令行入口在 M3 接入。

在项目根目录用 PowerShell 运行（Python 3.11 或更高版本）：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test]"
Copy-Item .env.example .env
.\.venv\Scripts\python -c "from ai_news_bot.db.database import init_db; init_db()"
.\.venv\Scripts\python -m pytest -v
```

默认数据库位于 `data/news.db`，重复初始化会保留已有数据。信息源位于 `config/sources.yaml`，每个源使用唯一 ID。环境变量优先于 `.env`。

RSS 抓取沿用同一组代理、超时和 User-Agent 设置。对启用 `fetch_full_text` 的信息源，仅为去重后且纯文本摘要短于 `MIN_SUMMARY_LENGTH_FOR_FULLTEXT` 的条目请求原文。正文提取失败时保留 RSS 摘要。
