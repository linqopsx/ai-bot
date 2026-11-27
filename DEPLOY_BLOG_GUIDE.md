# AI 前沿资讯机器人 — 后端部署与博客接入方案

> 本文件可直接交给另一个开发/运维对话执行部署与博客前端集成。

---

## 1. 系统概览与部署架构

本项目 `ai-news-bot` 是一个基于 Python 3.11+ 的 AI 前沿资讯采集与展示后端，内置：
- **RSS 增量采集**（已配置 11 个国内外主流 AI 厂商/媒体源：OpenAI、Google AI、DeepMind、Hugging Face、DeepSeek、通义实验室 Qwen、字节跳动 Seed、智谱 AI、月之暗面 Kimi、腾讯混元、量子位）
- **LLM 中文结构化加工**（过滤非 AI 与低价值 P2 噪音，输出 P0/P1 分级、中文标题、一句话结论、核心看点、简评、标签与每日 Markdown 日报）
- **SQLite 持久化存储**（单文件 `data/news.db`，开启 WAL 模式）
- **FastAPI 公开只读接口 + 聚合 RSS + 内置 APScheduler 定时调度**

### 推荐架构
```text
博客前端 (https://yourblog.com/ai-news)
        │  HTTPS GET (CORS)
        ▼
Nginx / Caddy (HTTPS 反向代理: https://news-api.yourblog.com)
        │  HTTP 127.0.0.1:8000
        ▼
ai-news-bot serve (单进程 uvicorn + FastAPI + APScheduler + SQLite)
```

> **重要约束**：因为使用 SQLite + 内置 APScheduler，生产环境请保持 **单进程（`workers=1`）** 运行，避免多个进程重复触发定时任务。

---

## 2. 后端部署方案（二选一）

### 方案 A：Linux 服务器直接运行 + systemd（最轻量，推荐）

#### 2.1 拉取代码并安装依赖
```bash
git clone https://github.com/linqopsx/ai-bot.git /opt/ai-news-bot
cd /opt/ai-news-bot
python3.11 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e .
```

#### 2.2 配置 `.env`
```bash
cp .env.example .env
chmod 600 .env
```

按实际环境填写 `.env`（**切勿提交到 Git**）：
```dotenv
DATABASE_URL=sqlite:///./data/news.db
SOURCES_CONFIG_PATH=./config/sources.yaml

# LLM 配置（OpenAI 兼容接口）
LLM_BASE_URL=https://api.huanling.icu/v1
LLM_API_KEY=<填入你的真实 API Key>
LLM_MODEL=gpt-6.2-sol
LLM_REASONING_EFFORT=high
LLM_TIMEOUT_SECONDS=120
LLM_MAX_RETRIES=4

# 海外服务器留空即可；国内服务器按需填代理
HTTP_PROXY=
HTTP_TIMEOUT_SECONDS=15
USER_AGENT=AINewsBot/1.0 (+https://<你的博客域名>)

# 采集与批处理控制
MIN_SUMMARY_LENGTH_FOR_FULLTEXT=300
MAX_ITEMS_PER_FEED=20
MAX_INPUT_CHARS_FOR_LLM=12000
FETCH_BATCH_LIMIT_PER_RUN=20

# 定时调度（单进程开启）
ENABLE_SCHEDULER=true
FETCH_INTERVAL_MINUTES=30
DIGEST_CRON_HOUR=21
DIGEST_CRON_MINUTE=0
TIMEZONE=Asia/Shanghai

# HTTP 服务与博客跨域
API_HOST=127.0.0.1
API_PORT=8000
CORS_ALLOW_ORIGINS=https://<你的博客域名>,http://localhost:3000
ADMIN_API_KEY=<用 openssl rand -urlsafe 24 生成强随机密钥>
SITE_TITLE=AI 前沿资讯
SITE_LINK=https://<你的博客域名>/ai-news
```

#### 2.3 初始化数据库并跑通首次数据
```bash
.venv/bin/ai-news-bot init-db
.venv/bin/ai-news-bot run
.venv/bin/ai-news-bot digest
```

#### 2.4 配置 `systemd` 常驻守护
创建 `/etc/systemd/system/ai-news-bot.service`：
```ini
[Unit]
Description=AI Frontier News Bot API & Scheduler
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/ai-news-bot
EnvironmentFile=/opt/ai-news-bot/.env
ExecStart=/opt/ai-news-bot/.venv/bin/ai-news-bot serve
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

启动服务：
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now ai-news-bot
sudo systemctl status ai-news-bot
```

---

### 方案 B：Docker Compose 部署

在项目根目录创建 `Dockerfile`：
```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
RUN pip install --no-cache-dir .
EXPOSE 8000
CMD ["ai-news-bot", "serve"]
```

创建 `docker-compose.yml`：
```yaml
services:
  ai-news-bot:
    build: .
    container_name: ai-news-bot
    restart: unless-stopped
    env_file:
      - .env
    environment:
      - API_HOST=0.0.0.0
      - API_PORT=8000
    ports:
      - "127.0.0.1:8000:8000"
    volumes:
      - ./data:/app/data
      - ./config/sources.yaml:/app/config/sources.yaml:ro
```

启动：
```bash
docker compose up -d --build
```

---

## 3. HTTPS 反向代理配置

### Nginx 示例（独立子域名 `news-api.yourblog.com` 或挂载到博客 `/ai-news-api/`）
```nginx
server {
    listen 443 ssl http2;
    server_name news-api.yourblog.com;

    # ssl_certificate / ssl_certificate_key 按你现有证书配置

    location /api/v1/ {
        proxy_pass http://127.0.0.1:8000/api/v1/;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 180s;
    }
}
```

> 若博客本身已有 Nginx，也可以直接把 `location /ai-news-api/ { proxy_pass http://127.0.0.1:8000/api/v1/; }` 挂在**博客同域名下**，还能彻底省去跨域问题。

### Caddy 示例（自动 HTTPS）
```caddy
news-api.yourblog.com {
    reverse_proxy 127.0.0.1:8000
}
```

---

## 4. 后端上线自检清单

```bash
# 1. 公开文章列表
curl -s "https://news-api.yourblog.com/api/v1/articles?page=1&page_size=5" | head -c 400

# 2. 最新日报
curl -s "https://news-api.yourblog.com/api/v1/digests/latest"

# 3. 筛选元数据（标签 + 信源计数）
curl -s "https://news-api.yourblog.com/api/v1/meta/filters"

# 4. 二次聚合 RSS
curl -I "https://news-api.yourblog.com/api/v1/feed.xml"

# 5. 信源健康检查（需带管理密钥）
curl -s -H "X-API-Key: <你的 ADMIN_API_KEY>" "https://news-api.yourblog.com/api/v1/admin/sources-health"
```

---

## 5. 博客前端接入方案

### 5.1 前端需要用到的公开接口

| 接口 | 用途 | 常用参数 |
| :--- | :--- | :--- |
| `GET /api/v1/digests/latest` | 顶部“今日 AI 焦点”综述卡片 | 无 |
| `GET /api/v1/meta/filters` | 渲染标签云 / 信源筛选器 | 无 |
| `GET /api/v1/articles` | 资讯卡片流 + 分页 + 筛选 | `page`, `page_size`, `priority=P0,P1`, `region=global\|cn`, `category`, `tag`, `q` |
| `GET /api/v1/feed.xml` | 页面右上角“RSS 订阅”按钮链接 | 无 |

### 5.2 文章列表响应结构
```json
{
  "total": 42,
  "page": 1,
  "page_size": 20,
  "items": [
    {
      "id": 6,
      "title_zh": "中文标题",
      "summary_one_liner": "一句话核心结论",
      "highlights": ["核心看点 1", "核心看点 2"],
      "commentary": "技术与行业简评",
      "priority": "P0",
      "tags": ["OpenAI", "多模态"],
      "category": "official",
      "region": "global",
      "source_name": "Google AI Blog",
      "source_url": "https://...",
      "published_at": "2026-11-24T16:00:00Z"
    }
  ]
}
```

### 5.3 推荐页面布局（适合新建 `/ai-news` 独立页面）
1. **页头**：标题“AI 前沿资讯” + 右侧“订阅 RSS”链接（指向 `/api/v1/feed.xml`）。
2. **今日焦点卡片**：调用 `/api/v1/digests/latest`，渲染 `title` 与 `overview_md`（无日报时自动隐藏，不报错）。
3. **筛选条**：
   - 地区切换：全部 / 国内 (`cn`) / 海外 (`global`)
   - 重要度：全部 / 重磅 (`P0`) / 值得看 (`P1`)
   - 关键词搜索框 (`q`) + 热门标签点击筛选 (`tag`)
4. **资讯卡片流**：
   - 卡片顶部：`P0`（醒目高亮徽章）或 `P1` + 信源名 + 相对时间（如 `3 小时前`）
   - 标题：`title_zh`（点击新标签页打开 `source_url`）
   - 摘要：`summary_one_liner`
   - 展开/列表：`highlights`  bullet list + `commentary` 灰底引用块
   - 底部：可点击筛选的 `tags` 胶囊
5. **分页 / 加载更多**：根据 `total` 和 `page * page_size` 控制翻页。

---

## 6. 给另一个对话的直接提示词（复制即用）

```text
请帮我把 AI 前沿资讯机器人部署上线并接入我的博客：

1. 后端仓库地址：https://github.com/linqopsx/ai-bot.git
2. 参考仓库内的 DEPLOY_BLOG_GUIDE.md 完成：
   - 后端服务部署（按我当前服务器环境选择 systemd 或 Docker Compose）
   - Nginx/Caddy HTTPS 反向代理（配置好 CORS 允许我的博客域名访问）
   - 运行 init-db / run / digest 并通过 curl 验证所有 /api/v1/* 接口返回 200
3. 在我的博客项目中新增一个“AI 前沿资讯”页面（如 /ai-news），按 DEPLOY_BLOG_GUIDE.md 第 5 节的布局与接口契约实现：
   - 顶部展示最新日报（/api/v1/digests/latest）
   - 筛选栏支持地区（全部/国内/海外）、分级（P0/P1）、标签和关键词搜索
   - 卡片流展示中文标题、一句话结论、核心看点、简评、来源与原文链接，并带分页和 RSS 订阅入口
   - 页面风格与我现有博客主题保持一致，适配移动端与深浅色模式。
```
