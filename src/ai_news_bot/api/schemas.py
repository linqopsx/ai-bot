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
