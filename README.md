# AI 前沿资讯机器人

项目按 M1–M4 开发。M1 提供配置读取、结构化日志与 SQLite 存储。采集、LLM 加工、博客接口分别在后续阶段接入。

在项目根目录用 PowerShell 运行（Python 3.11 或更高版本）：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test]"
Copy-Item .env.example .env
.\.venv\Scripts\python -c "from ai_news_bot.db.database import init_db; init_db()"
.\.venv\Scripts\python -m pytest -v
```

默认数据库位于 `data/news.db`，重复初始化会保留已有数据。信息源位于 `config/sources.yaml`，每个源使用唯一 ID。环境变量优先于 `.env`。本阶段不需要 LLM 密钥。后续启用在线服务前，请替换示例密钥与站点地址。
