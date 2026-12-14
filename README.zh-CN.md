# AI 前沿资讯机器人

<p align="left">
  <a href="https://github.com/linqopsx/ai-bot/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/linqopsx/ai-bot/actions/workflows/ci.yml/badge.svg" /></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square&logo=fastapi&logoColor=white" />
  <a href="./LICENSE"><img alt="License MIT" src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" /></a>
</p>

<p align="left">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <strong>简体中文</strong>
</p>

支持 RSS/Atom 与精选 X 账号增量采集、SQLite 存储、LLM 中文摘要与优先级筛选（P0/P1）及日报生成，并通过 FastAPI 和聚合 RSS 向博客提供已发布的资讯。

## 快速开始（Python 3.11+）

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test]"
Copy-Item .env.example .env
.\.venv\Scripts\python -m ai_news_bot.cli init-db
.\.venv\Scripts\python -m pytest -v
```

默认数据库位于 `data/news.db`，信息源配置位于 `config/sources.yaml`，环境变量优先于 `.env`。

采集可直接运行；加工前需在 `.env` 中配置 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`（支持 Chat Completions JSON 模式的模型）：

```powershell
.\.venv\Scripts\ai-news-bot fetch
.\.venv\Scripts\ai-news-bot process
.\.venv\Scripts\ai-news-bot run
.\.venv\Scripts\ai-news-bot digest
.\.venv\Scripts\ai-news-bot digest --date 2026-11-27
.\.venv\Scripts\ai-news-bot serve
```

启动后访问 `http://localhost:8000/docs` 查看交互式 OpenAPI 文档。

## 公开接口

| 公开接口 | 用途 |
| --- | --- |
| `GET /api/v1/articles` | 分页查看已发布文章，支持 `priority`、`category`、`region`、`tag`、`q` 和 `since` |
| `GET /api/v1/articles/{id}` | 查看已发布文章详情 |
| `GET /api/v1/digests/latest` | 查看最新日报及其文章 |
| `GET /api/v1/digests` | 分页查看日报 |
| `GET /api/v1/meta/filters` | 获取标签计数、源计数与筛选选项 |
| `GET /api/v1/feed.xml` | 订阅最新的 30 篇已发布文章 |

## 管理接口（`X-API-Key`）

- `POST /api/v1/admin/run-pipeline` — 手动触发采集与加工流水线
- `POST /api/v1/admin/generate-digest` — 生成或更新指定日期日报
- `GET /api/v1/admin/sources-health` — 查看全部信息源健康状态与失败记录

详细文档见 `docs/` 目录（[API 规范](./docs/BLOG_API_SPEC.md) · [部署指南](./docs/DEPLOY_BLOG_GUIDE.md) · [系统设计](./docs/SPEC.md)）。

## 许可

基于 [MIT](./LICENSE) 协议开源。
