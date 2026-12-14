from datetime import UTC, datetime
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, Json, StringConstraints

from ai_news_bot.config import SourceConfig

T = TypeVar("T")


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


UtcDateTime = Annotated[datetime, AfterValidator(as_utc)]
DateInput = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


class Pagination(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=50)


class ArticleFilters(Pagination):
    priority: str | None = None
    category: str | None = None
    region: str | None = None
    tag: str | None = None
    q: str | None = None
    since: UtcDateTime | None = None


class Page(BaseModel, Generic[T]):
    total: int
    page: int
    page_size: int
    items: list[T]


class Article(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title_zh: str
    summary_one_liner: str
    highlights: Json[list[str]] = Field(validation_alias="highlights_json")
    commentary: str
    priority: Literal["P0", "P1", "P2"]
    tags: Json[list[str]] = Field(validation_alias="tags_json")
    category: str
    region: str
    source_name: str
    source_url: str
    published_at: UtcDateTime


class Digest(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    digest_date: str
    title: str
    overview_md: str
    article_ids: Json[list[int]] = Field(validation_alias="article_ids_json")
    created_at: UtcDateTime


class DigestDetail(Digest):
    articles: list[Article] = Field(default_factory=list)


class TagCount(BaseModel):
    name: str
    count: int


class SourceCount(TagCount):
    id: str


class FilterMetadata(BaseModel):
    tags: list[TagCount]
    sources: list[SourceCount]
    categories: list[str]
    regions: list[str]
    priorities: list[str]


class ResetFields(BaseModel):
    event_type: Literal["confirmed_reset", "upcoming_reset", "hint", "outage", "none"]
    scope: Literal["all", "plus", "pro", "weekly", "5h", "unknown"]
    effective_at: UtcDateTime | None
    expected_window_start: UtcDateTime | None
    expected_window_end: UtcDateTime | None
    confidence: float = Field(ge=0, le=1)
    summary_en: str
    summary_zh: str


class ResetSignal(ResetFields):
    model_config = ConfigDict(from_attributes=True)

    source_id: str
    source_name: str
    source_url: str
    published_at: UtcDateTime
    classifier: Literal["prefilter", "llm", "heuristic"]
    excerpt: str


class ResetPrediction(BaseModel):
    window_start: UtcDateTime | None = None
    window_end: UtcDateTime | None = None
    prob_24h: float | None = Field(default=None, ge=0, le=1)
    prob_48h: float | None = Field(default=None, ge=0, le=1)
    median_interval_days: float | None = None
    iqr_days: float | None = None
    days_since_last_reset: float | None = None
    sample_size: int
    reasons_en: list[str] = Field(default_factory=list)
    reasons_zh: list[str] = Field(default_factory=list)


class ResetRadarContent(BaseModel):
    schema_version: Literal[1] = 1
    status: Literal["announced_upcoming", "recently_reset", "high", "elevated", "low", "quiet"]
    likelihood_score: float = Field(ge=0, le=1)
    prediction: ResetPrediction
    last_confirmed_reset: ResetSignal | None
    active_announcement: ResetSignal | None
    recent_signals: list[ResetSignal] = Field(max_length=8)
    sources_monitored: list[str]


class ResetRadarSnapshot(ResetRadarContent):
    generated_at: UtcDateTime
    content_hash: str


class RunPipelineInput(BaseModel):
    source_ids: list[str] | None = None


class RunPipelineOutput(BaseModel):
    fetched_new: int
    processed: int
    failed: int


class GenerateDigestInput(BaseModel):
    date: DateInput | None = None


class SourceHealth(SourceConfig):
    last_fetched_at: UtcDateTime | None = None
    last_success_at: UtcDateTime | None = None
    consecutive_failures: int = 0
    last_error: str | None = None
