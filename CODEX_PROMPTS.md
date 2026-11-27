# Codex 开发提示词（直接复制使用）

将 `SPEC.md` 放在项目根目录，然后按下面两种方式之一发给 Codex。

---

## 方式 A：分阶段推进（推荐，代码质量最高、不易跑偏）

### Prompt 1 — M1：项目骨架、配置与数据库
```text
请仔细阅读项目根目录的 SPEC.md，完成 Milestone 1：
1. 按 SPEC.md 第 2、3、4、5 节初始化项目目录结构、pyproject.toml、.env.example、config/sources.yaml 和 README.md。
2. 实现 config.py（pydantic-settings 读取 .env + PyYAML 读取 sources.yaml）与 logging_config.py。
3. 实现 db/database.py（SQLite WAL 模式 + 外键开启 + init_db）与 db/models.py（4 张表：sources_state、raw_items、ai_articles、daily_digests）。
4. 编写最小验证测试确认配置加载与建表正常，并运行 pytest 通过。
先不要实现 fetcher、processor 和 API。
```

### Prompt 2 — M2：RSS 采集、正文补抓与去重
```text
继续按 SPEC.md 第 6.1、6.2、6.3 节完成 Milestone 2：
1. 实现 fetchers/base.py（BaseFetcher 抽象基类、RawArticle、FetchResult）。
2. 实现 fetchers/extractor.py（URL 规范化、SHA256 哈希、HTML 转纯文本、trafilatura 正文抽取及异常降级）。
3. 实现 fetchers/rss.py（httpx + feedparser，支持代理、ETag/Last-Modified 304 跳过、仅对新入库且摘要过短的条目回源抓全文）。
4. 编写 tests/test_extractor.py 和 tests/test_rss_fetcher.py（全离线 mock），运行 pytest 确保全部通过。
```

### Prompt 3 — M3：LLM 结构化加工、日报与流水线
```text
继续按 SPEC.md 第 6.4、6.5、6.6 和第 8 节完成 Milestone 3：
1. 实现 processor/llm_client.py（OpenAI-compatible 客户端封装与重试）。
2. 实现 processor/summarizer.py（Pydantic 校验 LLMArticleOutput、分级与 is_published 规则、失败降级记录）。
3. 实现 processor/digest.py（按日期汇总已发布文章生成 Markdown 综述并 upsert 到 daily_digests）。
4. 实现 pipeline/runner.py（单源异常隔离、更新 sources_state、串联抓取与加工）以及 cli.py（init-db / fetch / process / run / digest / serve）。
5. 编写 tests/test_processor.py（mock LLM 返回正常 JSON、P2 过滤、非法 JSON 重试失败等场景），运行 pytest 确保全部通过。
```

### Prompt 4 — M4：FastAPI 博客展示接口、调度器与联调测试
```text
继续按 SPEC.md 第 7、8、9 节完成 Milestone 4：
1. 实现 scheduler.py（APScheduler 注册定时抓取与每日简报任务，受 ENABLE_SCHEDULER 控制）。
2. 实现 api/schemas.py、api/deps.py、api/routes/public.py（/api/v1/articles、/articles/{id}、/digests/latest、/digests、/meta/filters、/feed.xml）、api/routes/admin.py（X-API-Key 鉴权）以及 api/app.py（CORS + lifespan）。
3. 编写 tests/test_api.py 覆盖所有公开接口、筛选分页、RSS XML 输出、管理接口 401 与鉴权通过场景。
4. 运行全量 pytest 并检查所有测试通过，更新 README.md 补充安装、配置、启动和博客前端调用示例。
```

---

## 方式 B：一次性完整开发（适合直接丢给 Codex 云端任务）

```text
请严格按照项目根目录中的 SPEC.md 实现完整的 ai-news-bot Python 项目。

要求：
1. 严格遵守 SPEC.md 中的目录结构、数据库表字段、RSS 增量采集与正文降级逻辑、LLM 结构化输出 Schema、FastAPI 接口路径与返回格式。
2. 所有网络请求和 LLM 调用必须有超时与异常处理，单个 RSS 源失败不能中断整个批次。
3. 编写完整的离线单元测试（tests/test_extractor.py、test_rss_fetcher.py、test_processor.py、test_api.py），不要依赖真实外部网络或真实 API Key。
4. 完成后运行 pytest 确认 100% 通过，并在 README.md 中给出清晰的本地启动步骤与博客前端 fetch 调用示例。
```
