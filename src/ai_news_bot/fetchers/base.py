from abc import ABC, abstractmethod
from datetime import datetime

from pydantic import BaseModel, Field

from ai_news_bot.config import SourceConfig
from ai_news_bot.db.models import SourceState


class RawArticle(BaseModel):
    source_id: str
    url: str
    title: str
    author: str | None = None
    published_at: datetime
    raw_summary: str = ""
    full_text: str | None = None


class FetchResult(BaseModel):
    articles: list[RawArticle] = Field(default_factory=list)
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False


class BaseFetcher(ABC):
    @abstractmethod
    def fetch(self, source: SourceConfig, state: SourceState | None) -> FetchResult:
        """Fetch new articles and return metadata for the next poll."""
