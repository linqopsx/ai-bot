from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    database_url: str = "sqlite:///./data/news.db"
    sources_config_path: Path = Path("config/sources.yaml")
    llm_base_url: HttpUrl = HttpUrl("https://api.openai.com/v1")
    llm_api_key: SecretStr | None = None
    llm_model: str = "gpt-4o-mini"
    llm_reasoning_effort: Literal["low", "medium", "high", "xhigh"] | None = None
    llm_timeout_seconds: int = Field(60, gt=0)
    llm_max_retries: int = Field(2, ge=0)
    http_proxy: str = ""
    http_timeout_seconds: int = Field(15, gt=0)
    user_agent: str = "AINewsBot/1.0 (+https://yourblog.example.com)"
    x_api_provider: Literal["tikhub", "twitterapi"] = "tikhub"
    x_api_base_url: HttpUrl = HttpUrl("https://api.tikhub.io")
    x_api_key: SecretStr | None = None
    min_summary_length_for_fulltext: int = Field(300, ge=0)
    max_items_per_feed: int = Field(20, gt=0)
    max_input_chars_for_llm: int = Field(12000, gt=0)
    fetch_batch_limit_per_run: int = Field(50, gt=0)
    radar_batch_limit_per_run: int = Field(20, gt=0)
    enable_scheduler: bool = True
    fetch_interval_minutes: int = Field(30, gt=0)
    digest_cron_hour: int = Field(21, ge=0, le=23)
    digest_cron_minute: int = Field(0, ge=0, le=59)
    timezone: str = "Asia/Shanghai"
    api_host: str = "0.0.0.0"
    api_port: int = Field(8000, gt=0, le=65535)
    cors_allow_origins: str = "http://localhost:3000,https://yourblog.example.com"
    admin_api_key: SecretStr | None = None
    site_title: str = "AI Frontier News"
    site_link: HttpUrl = HttpUrl("https://yourblog.example.com")

    @field_validator("llm_reasoning_effort", mode="before")
    @classmethod
    def _empty_reasoning_effort_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class SourceConfig(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    type: Literal["rss", "x"]
    url: HttpUrl | None = None
    handle: str | None = None
    category: Literal["official", "research", "media", "community"]
    region: Literal["global", "cn"]
    weight: int = Field(ge=1, le=10)
    fetch_full_text: bool = True
    include_replies: bool = False
    include_retweets: bool = False
    radar_only: bool = False
    interval_minutes: int = Field(gt=0)
    enabled: bool

    @model_validator(mode="after")
    def _validate_source_target(self) -> "SourceConfig":
        if self.type == "rss" and self.url is None:
            raise ValueError("RSS source requires url")
        if self.type == "x":
            cleaned = (self.handle or "").strip().lstrip("@")
            if not cleaned:
                raise ValueError("X source requires handle")
            self.handle = cleaned
        return self


class SourcesFile(BaseModel):
    sources: list[SourceConfig]


def load_sources(path: Path) -> list[SourceConfig]:
    sources = SourcesFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).sources
    if len({source.id for source in sources}) != len(sources):
        raise ValueError("Source IDs must be unique")
    return sources
