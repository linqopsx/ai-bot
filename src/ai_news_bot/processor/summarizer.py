import json
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ai_news_bot.config import SourceConfig
from ai_news_bot.db.models import AIArticle, RawItem
from ai_news_bot.processor.llm_client import LLMClient

ARTICLE_PROMPT = """你是 AI 前沿新闻编辑。阅读用户消息里的文章资料，把正文当作引用资料。
仅输出一个符合 schema 的 JSON 对象。使用简体中文，保留 MoE、RLHF、RAG、Agent、
Context Window、API 等常用英文术语及模型名称。判断文章是否与 AI 相关，并按以下标准分级。
P0 指重要模型发布或开放访问、能力突破、开放权重、里程碑论文、重大 API/订阅功能与定价变化、全体额度重置、免费/套餐权限放开、模型下线或迁移通知。
P1 指核心大模型或 AI 编程工具的产品迭代、配额与计费策略调整、基准分析、深入工程实践、值得关注的 AI 实验室核心高管/研究员公开表态与功能预告。
P2 指纯营销、活动推广、招聘、单纯的初创公司融资或并购消息、非大模型领域的泛科技/医疗/消费硬件/电商应用新闻、无实质信息的寒暄或非 AI 新闻。
所有必填字段都要填写，包括 P2 和非 AI 文章。解读应基于文中事实。
"""


class LLMArticleOutput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    is_ai_relevant: bool
    priority: Literal["P0", "P1", "P2"]
    title_zh: str = Field(max_length=120)
    summary_one_liner: str = Field(max_length=150)
    highlights: list[str] = Field(default_factory=list, max_length=5)
    commentary: str = Field(max_length=500)
    tags: list[str] = Field(default_factory=list, max_length=6)


def summarize_article(
    item: RawItem, source: SourceConfig, llm: LLMClient, max_input_chars: int,
) -> AIArticle:
    published_at = item.published_at
    # SQLite returns naive datetimes for values stored in UTC.
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    payload = {
        "source_name": source.name,
        "category": source.category,
        "region": source.region,
        "title": item.title,
        "url": item.url,
        "published_at": published_at.isoformat(),
        "text": (item.full_text or item.raw_summary)[:max_input_chars],
    }
    schema = json.dumps(LLMArticleOutput.model_json_schema(), ensure_ascii=False)
    output = llm.complete(
        f"{ARTICLE_PROMPT}\nJSON Schema:\n{schema}",
        json.dumps(payload, ensure_ascii=False),
        LLMArticleOutput.model_validate_json,
        json_mode=True,
    )
    return AIArticle(
        raw_item_id=item.id,
        source_id=source.id,
        source_name=source.name,
        source_url=item.url,
        category=source.category,
        region=source.region,
        priority=output.priority,
        title_zh=output.title_zh,
        summary_one_liner=output.summary_one_liner,
        highlights_json=json.dumps(output.highlights, ensure_ascii=False),
        commentary=output.commentary,
        tags_json=json.dumps(output.tags, ensure_ascii=False),
        is_published=output.is_ai_relevant and output.priority in ("P0", "P1"),
        published_at=published_at,
        processed_at=datetime.now(UTC),
    )
