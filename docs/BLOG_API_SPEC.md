# 博客“AI 前沿资讯”新页面 — 前端接口对接方案

> **适用场景**：博客主体已搭建完成，只需新增一个独立页面（如 `/ai-news`）用于展示后端 `ai-news-bot`（仓库：`https://github.com/linqopsx/ai-bot`）采集并加工后的 AI 前沿资讯。
> **接口特点**：全部公开接口均为 **只读 `GET`**、无需鉴权、已支持 CORS；直接通过 `API_BASE_URL` 配置接入即可。

---

## 1. 基础约定

- **Base URL**：由博客环境变量或站点配置注入，例如：
  - 独立子域：`https://news-api.yourblog.com/api/v1`
  - 或同域反代：`https://yourblog.com/ai-news-api`（Nginx 反代到后端 `/api/v1`）
- **编码与时间**：
  - 响应均为 `application/json; charset=utf-8`（`/feed.xml` 为 `application/rss+xml; charset=utf-8`）
  - 所有时间字段（`published_at`、`created_at`）均为 **UTC ISO 8601**，前端按用户本地时区（或 `Asia/Shanghai`）格式化展示。
- **数据可见性**：所有公开接口仅返回 `is_published = true`（即 AI 相关且分级为 `P0` 或 `P1`）的内容，不包含被过滤的 `P2` 噪音。

---

## 2. TypeScript 类型定义（直接复用）

```ts
export type Priority = "P0" | "P1";
export type Category = "official" | "research" | "media" | "community";
export type Region = "global" | "cn";

export interface Article {
  id: number;
  title_zh: string;
  summary_one_liner: string;
  highlights: string[];
  commentary: string;
  priority: Priority;
  tags: string[];
  category: Category;
  region: Region;
  source_name: string;
  source_url: string;
  published_at: string; // UTC ISO 8601
}

export interface Page<T> {
  total: number;
  page: number;
  page_size: number;
  items: T[];
}

export interface Digest {
  id: number;
  digest_date: string; // YYYY-MM-DD
  title: string;
  overview_md: string; // Markdown 文本
  article_ids: number[];
  created_at: string;  // UTC ISO 8601
}

export interface DigestDetail extends Digest {
  articles: Article[];
}

export interface TagCount {
  name: string;
  count: number;
}

export interface SourceCount {
  id: string;
  name: string;
  count: number;
}

export interface FilterMetadata {
  tags: TagCount[];
  sources: SourceCount[];
  categories: Category[];
  regions: Region[];
  priorities: Priority[];
}
```

---

## 3. 公开接口明细

### 3.1 文章列表（核心接口）
- **`GET /articles`**
- **Query 参数**（全部可选）：

| 参数 | 类型 | 默认值 / 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `page` | `int` | `1`（`>= 1`） | 页码 |
| `page_size` | `int` | `20`（`1 ~ 50`） | 每页条数 |
| `priority` | `string` | 无 | 逗号分隔，如 `P0` 或 `P0,P1`（不区分大小写） |
| `region` | `string` | 无 | `global`（海外）或 `cn`（国内） |
| `category` | `string` | 无 | `official` / `research` / `media` / `community` |
| `tag` | `string` | 无 | 单个标签精确匹配（不区分大小写） |
| `q` | `string` | 无 | 对 `title_zh` 和 `summary_one_liner` 做模糊搜索 |
| `since` | `string` | 无 | ISO 8601 时间，仅返回 `published_at >= since` 的文章 |

- **排序规则**：固定按 `published_at DESC, id DESC`。
- **响应**：`200 OK` → `Page<Article>`

```json
{
  "total": 42,
  "page": 1,
  "page_size": 20,
  "items": [
    {
      "id": 6,
      "title_zh": "谷歌在六国免费推出 Gemini 任务模式，支持电话预约和跨应用操作",
      "summary_one_liner": "谷歌开始在美国、日本、韩国、加拿大、澳大利亚和印度免费推送任务模式。",
      "highlights": ["支持跨应用任务编排", "关键支付环节保留用户确认"],
      "commentary": "将多应用动作串成统一流程，但跨站实际完成率仍待观察。",
      "priority": "P1",
      "tags": ["Google", "Gemini", "Agent"],
      "category": "official",
      "region": "global",
      "source_name": "Google AI Blog",
      "source_url": "https://blog.google/...",
      "published_at": "2026-11-24T16:00:00Z"
    }
  ]
}
```

---

### 3.2 单篇文章详情（可选，用于弹窗或独立详情页）
- **`GET /articles/{article_id}`**
- **响应**：`200 OK` → `Article`；不存在或未发布时返回 `404`。

---

### 3.3 最新 AI 日报（页面顶部“今日焦点”卡片）
- **`GET /digests/latest`**
- **响应**：`200 OK` → `DigestDetail`（包含 `overview_md` Markdown 综述与关联的 `articles` 数组）。
- **边界处理**：数据库尚无日报时返回 `404`，**前端应静默忽略并隐藏日报模块，不要报错阻断文章列表**。

---

### 3.4 历史日报列表（可选，用于“往期日报”切换或归档抽屉）
- **`GET /digests?page=1&page_size=10`**
- **响应**：`200 OK` → `Page<Digest>`，按 `digest_date DESC` 排序。

---

### 3.5 筛选器元数据（用于渲染标签胶囊和统计）
- **`GET /meta/filters`**
- **响应**：`200 OK` → `FilterMetadata`（`tags` 与 `sources` 已按文章数倒序排好）。

```json
{
  "tags": [{ "name": "OpenAI", "count": 12 }, { "name": "DeepSeek", "count": 8 }],
  "sources": [{ "id": "google-ai-blog", "name": "Google AI Blog", "count": 15 }],
  "categories": ["official", "research", "media", "community"],
  "regions": ["global", "cn"],
  "priorities": ["P0", "P1"]
}
```

---

### 3.6 中文聚合 RSS 源
- **`GET /feed.xml`**
- **响应**：`200 OK`，`application/rss+xml; charset=utf-8`，包含最新 30 篇已发布文章。
- **前端用法**：直接放一个“订阅 RSS”按钮 `<a href="${API_BASE_URL}/feed.xml" target="_blank" rel="noopener noreferrer">RSS 订阅</a>`。

---

## 4. 新页面交互与请求编排建议

### 4.1 首屏加载
并行发起 3 个请求，互不阻塞：
```ts
const [digestRes, metaRes, articlesRes] = await Promise.allSettled([
  fetch(`${API_BASE_URL}/digests/latest`).then((r) => (r.ok ? r.json() : null)),
  fetch(`${API_BASE_URL}/meta/filters`).then((r) => (r.ok ? r.json() : null)),
  fetch(`${API_BASE_URL}/articles?page=1&page_size=20`).then((r) => r.json()),
]);
```

### 4.2 页面模块与字段映射
1. **顶部栏**：页面标题“AI 前沿资讯” + 右侧 `RSS 订阅` 按钮（`/feed.xml`）。
2. **今日焦点卡片**（`digestRes` 有数据时展示）：
   - 标题：`digest.title` + 日期 `digest.digest_date`
   - 正文：Markdown 渲染 `digest.overview_md`
3. **筛选条**（任意条件变化时将 `page` 重置为 `1` 并重新请求 `/articles`）：
   - 地区 Tab：`全部` / `国内 (cn)` / `海外 (global)`
   - 分级切换：`全部` / `重磅 (P0)` / `值得看 (P1)`
   - 搜索框：输入防抖 `300ms` 传 `q`
   - 热门标签条：取 `meta.tags.slice(0, 12)`，点击切换 `tag`（再次点击取消）
4. **资讯卡片列表**（遍历 `items`）：
   - 顶行：`priority` 徽章（`P0` 高亮醒目色，`P1` 常规色） + `source_name` + `region` 标识 + 格式化后的 `published_at`
   - 标题：`title_zh`（点击外链打开 `source_url`，`target="_blank" rel="noopener noreferrer"`）
   - 摘要：`summary_one_liner`
   - 看点：`highlights` 渲染为无序列表（数组为空时不渲染）
   - 简评：`commentary` 渲染为柔和底色引用块
   - 底部：`tags` 胶囊（点击可直接按该标签筛选）
5. **分页与状态**：
   - 支持上一页/下一页或“加载更多”（总页数 `Math.ceil(total / page_size)`）
   - 补齐加载骨架屏、空结果提示（含“清空筛选”按钮）、接口异常重试按钮。

---

## 5. 发给博客对话的直接指令（复制即用）

```text
请在我当前博客项目中新增一个“AI 前沿资讯”展示页面（路由如 /ai-news，并在导航栏加入口）。

接口规格请严格按 BLOG_API_SPEC.md 实现：
1. 将后端地址做成可配置项（如 VITE_AI_NEWS_API_BASE / NEXT_PUBLIC_AI_NEWS_API_BASE，默认指向 /ai-news-api）。
2. 对接 4 个公开只读接口：
   - GET /digests/latest（顶部今日焦点卡片，404 时静默隐藏）
   - GET /meta/filters（热门标签筛选条）
   - GET /articles（分页 + 地区 global/cn + 分级 P0/P1 + 标签 + 防抖搜索 q）
   - GET /feed.xml（右上角 RSS 订阅按钮）
3. 卡片展示：P0/P1 徽章、来源名、本地时间、中文标题（外链原文）、一句话结论、核心看点列表、简评块、可点击筛选的标签胶囊。
4. 视觉风格完全复用我博客现有的主题样式、字体与深浅色模式，适配移动端，补齐加载骨架屏、空态和错误重试。
```
