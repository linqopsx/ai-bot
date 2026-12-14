import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot import cli
from ai_news_bot.api.app import create_app
from ai_news_bot.config import Settings, load_sources
from ai_news_bot.db.database import create_db_engine, init_db
from ai_news_bot.db.models import AIArticle, CodexResetFailure, CodexResetSignal, RawItem
from ai_news_bot.fetchers import x
from ai_news_bot.fetchers.extractor import hash_url
from ai_news_bot.pipeline.runner import PipelineRunner
from ai_news_bot.processor import llm_client
from ai_news_bot.processor.reset_radar import build_reset_radar_snapshot

NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
REPLIES = "x-tibo-replies"


@pytest.fixture
def runner(tmp_path: Path) -> Iterator[PipelineRunner]:
    settings = Settings(
        _env_file=None, database_url=str(URL.create("sqlite", database=str(tmp_path / "radar.db"))),
        sources_config_path=Path(__file__).resolve().parents[1] / "config/sources.yaml",
        enable_scheduler=False, llm_api_key="offline", llm_max_retries=0,
        x_api_provider="tikhub", x_api_key="offline", fetch_batch_limit_per_run=1,
    )
    engine = create_db_engine(settings.database_url)
    init_db(engine)
    yield PipelineRunner(settings, sessionmaker(engine))
    engine.dispose()


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock()
    mock.return_value.__enter__.return_value = mock
    monkeypatch.setattr(llm_client, "OpenAI", mock)
    return mock


def reply(**fields: object) -> SimpleNamespace:
    message = SimpleNamespace(content=json.dumps(fields))
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def verdict(event: str, **overrides: object) -> SimpleNamespace:
    return reply(**{
        "event_type": event, "scope": "weekly", "effective_at": None,
        "expected_window_start": None, "expected_window_end": None, "confidence": 0.9,
        "summary_en": "Weekly reset", "summary_zh": "每周额度重置", **overrides,
    })


def raw(source: str, title: str, at: datetime = NOW, status: str = "pending") -> RawItem:
    url = f"https://example.test/{source}/{title}/{at.timestamp()}"
    return RawItem(
        source_id=source, url=url, url_hash=hash_url(url), title=title,
        published_at=at, fetched_at=at, status=status,
    )


def signal(db: Session, event: str, at: datetime, *, scope: str = "all", **fields: datetime) -> None:
    item = raw("openai-status" if event == "outage" else REPLIES, event, at, "processed")
    db.add(item)
    db.flush()
    db.add(CodexResetSignal(
        raw_item_id=item.id, source_id=item.source_id, source_name="Source", source_url=item.url,
        published_at=at, event_type=event, scope=scope, confidence=0.8, classifier="llm",
        summary_en=event, summary_zh="测试信号", excerpt="post", created_at=at, **fields,
    ))


def test_reply_source_does_not_claim_blog_posts(
    runner: PipelineRunner, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = {s.id: s for s in load_sources(runner.settings.sources_config_path)}
    assert not sources["x-tibo"].include_replies and not sources["x-tibo"].radar_only
    assert sources[REPLIES].include_replies and sources[REPLIES].radar_only
    assert sources["openai-status"].radar_only
    paths = []

    def handle(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path.split("/")[-1])
        return httpx.Response(200, json={"code": 200, "data": {"timeline": [
            {"tweet_id": "1", "text": "Normal post"},
            {"tweet_id": "2", "text": "Thanks", "in_reply_to_status_id_str": "1"},
            {"tweet_id": "3", "text": "Weekly reset?", "isReply": True, "author": {"screen_name": "other"}},
            {"tweet_id": "4", "text": "RT @test", "isReply": True},
            {"tweet_id": "5", "text": "Weekly reset", "conversation_id": "1"},
        ]}})

    monkeypatch.setattr(x, "Client", lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handle)))
    assert runner.run_fetch([REPLIES]).fetched_new == 2
    assert runner.run_fetch(["x-tibo"]).fetched_new == 1
    assert paths == ["fetch_user_tweet_replies", "fetch_user_post_tweet"]
    with runner.sessions() as db:
        assert db.scalars(select(RawItem.source_id).order_by(RawItem.id)).all() == [REPLIES, REPLIES, "x-tibo"]


def test_run_all_isolates_radar_before_blog_limit_and_retries_nothing(
    runner: PipelineRunner, sdk: MagicMock,
) -> None:
    with runner.sessions.begin() as db:
        db.add_all([
            raw("x-tibo", "New release", NOW - DAY), raw(REPLIES, "Thanks!"),
            raw(REPLIES, "Reset weekly limits", NOW - HOUR),
            raw("openai-status", "Elevated Codex errors", NOW - 2 * HOUR),
        ])
    complete = sdk.chat.completions.create
    complete.side_effect = [
        reply(is_ai_relevant=True, priority="P1", title_zh="发布", summary_one_liner="版本发布", commentary="更新"),
        verdict("confirmed_reset", effective_at="2026-12-14T18:00:00+08:00"), verdict("outage"),
    ]
    assert runner.run_all(source_ids=[]).process.processed == 1
    assert runner.run_reset_radar().processed == 0
    assert complete.call_count == 3
    assert complete.call_args.kwargs["response_format"] == {"type": "json_object"}
    with runner.sessions() as db:
        assert db.scalars(select(AIArticle.source_id)).all() == ["x-tibo"]
        assert db.scalars(select(RawItem.status).order_by(RawItem.id)).all() == [
            "processed", "skipped", "processed", "processed",
        ]
        snapshot = build_reset_radar_snapshot(db, NOW)
        assert snapshot["last_confirmed_reset"]["effective_at"] == "2026-12-14T10:00:00Z"
        assert [s["event_type"] for s in snapshot["recent_signals"]] == ["confirmed_reset", "outage"]


def test_prefilter_never_opens_llm_and_keeps_blog_state(runner: PipelineRunner, sdk: MagicMock) -> None:
    with runner.sessions.begin() as db:
        db.add_all([
            raw(REPLIES, "great work"), raw("x-tibo", "Codex update", status="failed"),
            raw("x-openai", "ChatGPT limit reset"), raw("openai-status", "Elevated API latency"),
            raw("openai-status", "Codex maintenance"), raw("openai-blog", "Codex reset"),
        ])
    assert runner.run_reset_radar().skipped == 5
    sdk.assert_not_called()
    with runner.sessions() as db:
        assert all(
            (s.event_type, s.confidence, s.classifier) == ("none", 0.0, "prefilter")
            for s in db.scalars(select(CodexResetSignal))
        )
        assert db.scalars(select(RawItem.status).order_by(RawItem.id)).all() == [
            "skipped", "failed", "pending", "skipped", "skipped", "pending",
        ]
        assert build_reset_radar_snapshot(db, NOW)["status"] == "quiet"


def test_no_key_and_invalid_llm_output_can_be_retried(runner: PipelineRunner, sdk: MagicMock) -> None:
    with runner.sessions.begin() as db:
        db.add_all([raw(REPLIES, "5-hour limits"), raw("x-openai", "Codex reset", NOW - HOUR)])
    key = runner.settings.llm_api_key
    runner.settings.llm_api_key = None
    with pytest.raises(llm_client.LLMConfigurationError):
        runner.run_all(source_ids=[])
    sdk.assert_not_called()
    with runner.sessions() as db:
        # Missing API key must propagate without burning per-item retry budgets.
        assert db.scalars(select(RawItem.status).order_by(RawItem.id)).all() == ["pending", "pending"]
        assert not db.scalar(select(CodexResetSignal))
        assert db.scalars(select(CodexResetFailure)).all() == []

    runner.settings.llm_api_key = key
    complete = sdk.chat.completions.create
    complete.side_effect = [verdict("hint", confidence="0.8"), verdict("hint"), verdict("none")]
    assert runner.run_reset_radar().failed == 1
    assert runner.run_reset_radar().skipped == 1
    assert complete.call_count == 3
    with runner.sessions() as db:
        item = db.scalars(select(RawItem).where(RawItem.source_id == REPLIES)).one()
        assert item.status == "skipped" and item.error_msg is None
        assert db.scalars(select(CodexResetSignal.classifier)).all() == ["llm", "llm"]
        assert db.scalars(select(CodexResetFailure)).all() == []


def test_cadence_dedup_and_window(runner: PipelineRunner) -> None:
    with runner.sessions.begin() as db:
        for days in (28, 23, 16, 7):
            signal(db, "confirmed_reset", NOW - days * DAY)
        signal(db, "confirmed_reset", NOW - 7 * DAY + 12 * HOUR)
        signal(db, "confirmed_reset", NOW - 7 * DAY + 13 * HOUR)
        result = build_reset_radar_snapshot(db, NOW)
        prediction = result["prediction"]
        assert prediction["sample_size"] == 4
        assert prediction["days_since_last_reset"] == prediction["median_interval_days"] == 7
        assert prediction["iqr_days"] == 2
        assert prediction["window_start"] == "2026-12-13T12:00:00Z"
        assert prediction["window_end"] == "2026-12-15T12:00:00Z"
        assert result["status"] == "elevated"
        assert 0.15 <= prediction["prob_24h"] <= 0.25
        assert prediction["prob_48h"] > prediction["prob_24h"]
        signal(db, "hint", NOW - HOUR)
        signal(db, "outage", NOW)
        result = build_reset_radar_snapshot(db, NOW)
        assert result["status"] == "high"
        assert result["likelihood_score"] == result["prediction"]["prob_24h"] >= 0.35
        assert result["prediction"]["prob_48h"] > result["prediction"]["prob_24h"]
        assert len(result["prediction"]["reasons_zh"]) == len(result["prediction"]["reasons_en"]) == 3


def test_two_resets_use_effective_time_and_one_interval(runner: PipelineRunner) -> None:
    with runner.sessions.begin() as db:
        signal(db, "confirmed_reset", NOW - 8 * DAY)
        signal(db, "confirmed_reset", NOW - HOUR, effective_at=NOW - 3 * DAY)
        result = build_reset_radar_snapshot(db, NOW)
        assert result["status"] == "elevated"
        prediction = result["prediction"]
        assert 0.15 <= prediction["prob_24h"] <= 0.25
        assert prediction["prob_48h"] > prediction["prob_24h"]
        assert prediction["median_interval_days"] == 5 and prediction["iqr_days"] == 0
        assert prediction["window_start"] == prediction["window_end"] == "2026-12-16T12:00:00Z"


def test_announcement_overrides_recent_reset_and_expires(runner: PipelineRunner) -> None:
    with runner.sessions.begin() as db:
        signal(db, "confirmed_reset", NOW - 2 * HOUR)
        signal(db, "hint", NOW - HOUR)
        result = build_reset_radar_snapshot(db, NOW)
        assert result["status"] == "recently_reset" and result["likelihood_score"] == 0.05
        assert result["prediction"]["prob_48h"] == 0.10
        signal(db, "upcoming_reset", NOW - 4 * DAY, expected_window_start=NOW, expected_window_end=NOW + DAY)
        result = build_reset_radar_snapshot(db, NOW)
        assert result["status"] == "announced_upcoming" and result["likelihood_score"] >= 0.85
        assert result["prediction"]["window_start"] == "2026-12-14T12:00:00Z"
        assert result["prediction"]["window_end"] == "2026-12-15T12:00:00Z"
        assert build_reset_radar_snapshot(db, NOW + 2 * DAY)["active_announcement"] is None
        signal(db, "upcoming_reset", NOW)
        assert build_reset_radar_snapshot(db, NOW + 2 * DAY)["status"] == "announced_upcoming"


def test_past_deadline_and_fulfilled_announcements_expire(runner: PipelineRunner) -> None:
    with runner.sessions.begin() as db:
        # 1. Explicit deadline passed -> expired even within 72h.
        signal(db, "upcoming_reset", NOW - 3 * HOUR, expected_window_end=NOW - HOUR)
        assert build_reset_radar_snapshot(db, NOW)["active_announcement"] is None
        # 2. Future start-only announcement (>72h after publication) remains active.
        signal(db, "upcoming_reset", NOW - 4 * DAY, expected_window_start=NOW + DAY)
        assert build_reset_radar_snapshot(db, NOW)["status"] == "announced_upcoming"
    with runner.sessions.begin() as db:
        db.query(CodexResetSignal).delete()
        # 3. Dated announcement fulfilled mid-window by compatible scope expires immediately.
        signal(db, "upcoming_reset", NOW - 5 * HOUR, scope="plus", expected_window_start=NOW - 2 * HOUR, expected_window_end=NOW + HOUR)
        # Incompatible scope (pro) must NOT consume the plus announcement.
        signal(db, "confirmed_reset", NOW - HOUR, scope="pro")
        assert build_reset_radar_snapshot(db, NOW)["status"] == "announced_upcoming"
        # Matching scope (plus) fulfills it.
        signal(db, "confirmed_reset", NOW - timedelta(minutes=30), scope="plus")
        assert build_reset_radar_snapshot(db, NOW)["active_announcement"] is None
        assert build_reset_radar_snapshot(db, NOW)["status"] == "recently_reset"
    with runner.sessions.begin() as db:
        db.query(CodexResetSignal).delete()
        # 4. Pre-announcement confirmation must not cancel a newly published announcement,
        # and a far-future announcement (>48h away) must not inflate 24h/48h probability.
        signal(db, "confirmed_reset", NOW - 3 * HOUR, scope="plus")
        signal(db, "upcoming_reset", NOW - HOUR, scope="plus", expected_window_start=NOW - 6 * HOUR, expected_window_end=NOW + 6 * HOUR)
        assert build_reset_radar_snapshot(db, NOW)["status"] == "announced_upcoming"
    with runner.sessions.begin() as db:
        db.query(CodexResetSignal).delete()
        signal(db, "upcoming_reset", NOW - 2 * HOUR, expected_window_start=NOW + 5 * DAY, expected_window_end=NOW + 6 * DAY)
        far = build_reset_radar_snapshot(db, NOW)
        assert far["status"] == "announced_upcoming"
        assert far["prediction"]["prob_24h"] == 0.0 and far["prediction"]["prob_48h"] == 0.0


def test_hint_and_outage_count_once_even_outside_latest_eight(runner: PipelineRunner) -> None:
    with runner.sessions.begin() as db:
        signal(db, "outage", NOW - 48 * HOUR)
        for hour in range(10):
            signal(db, "hint", NOW - hour * HOUR)
        signal(db, "none", NOW)
        result = build_reset_radar_snapshot(db, NOW)
        assert result["status"] == "elevated" and result["likelihood_score"] == 0.262
        assert result["prediction"]["prob_48h"] == 0.388
        assert len(result["recent_signals"]) == 8
        assert result["recent_signals"][0]["published_at"] == "2026-12-14T12:00:00Z"
        assert result["recent_signals"][-1]["published_at"] == "2026-12-14T05:00:00Z"
        assert build_reset_radar_snapshot(db, NOW + HOUR)["status"] == "elevated"
        assert build_reset_radar_snapshot(db, NOW + 3 * DAY)["status"] == "quiet"


def test_cli_export_matches_http_etag_and_skips_unchanged(
    runner: PipelineRunner, sdk: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "Settings", lambda: runner.settings)
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    with runner.sessions.begin() as db:
        db.add(raw(REPLIES, "Weekly limit reset", datetime.now(UTC) - HOUR))
    sdk.chat.completions.create.return_value = verdict("hint")
    path = tmp_path / "site" / "reset-radar.json"
    command = ["reset-radar", "--out", str(path)]
    assert cli.main([*command, "--extract"]) == 0
    assert json.loads(capsys.readouterr().out)["written"]
    original = path.read_bytes()
    mtime = path.stat().st_mtime_ns
    result = json.loads(original)
    assert result["schema_version"] == 1 and result["generated_at"].endswith("Z")
    assert result["recent_signals"][0]["summary_zh"] == "每周额度重置"
    assert result["sources_monitored"] == ["x-tibo", REPLIES, "x-openai", "openai-status"]
    payload = {k: v for k, v in result.items() if k not in ("generated_at", "content_hash")}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(canonical.encode()).hexdigest() == result["content_hash"]
    assert cli.main(command) == 0
    assert not json.loads(capsys.readouterr().out)["written"]
    assert path.read_bytes() == original and path.stat().st_mtime_ns == mtime
    with TestClient(create_app(runner.settings)) as client:
        url = "/api/v1/codex/reset-radar"
        first = client.get(url)
        assert first.status_code == 200
        assert first.json() == {**result, "generated_at": first.json()["generated_at"]}
        etag = first.headers["ETag"]
        assert etag == f'W/"{result["content_hash"][:20]}"'
        cached = client.get(url, headers={"If-None-Match": etag})
        assert cached.status_code == 304 and not cached.content and cached.headers["ETag"] == etag
        with runner.sessions.begin() as db:
            signal(db, "outage", datetime.now(UTC))
        updated = client.get(url, headers={"If-None-Match": etag})
        assert updated.status_code == 200 and updated.headers["ETag"] != etag
        assert updated.json()["status"] == "elevated"
    sdk.chat.completions.create.assert_called_once()


def test_failed_atomic_replace_preserves_previous_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "reset-radar.json"
    previous = b'{"content_hash":"old"}'
    path.write_bytes(previous)

    def failed_replace(temporary: Path, target: Path) -> None:
        assert temporary.parent == target.parent
        assert json.loads(temporary.read_bytes())["content_hash"] == "new"
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "replace", failed_replace)
    with pytest.raises(PermissionError, match="locked"):
        cli.write_reset_radar(path, {"content_hash": "new"})
    assert path.read_bytes() == previous
    assert list(tmp_path.iterdir()) == [path]


def test_imminent_announcement_beats_newer_far_future_announcement(runner: PipelineRunner) -> None:
    with runner.sessions.begin() as db:
        signal(
            db, "upcoming_reset", NOW - 3 * HOUR,
            expected_window_start=NOW + 10 * HOUR, expected_window_end=NOW + 18 * HOUR,
        )
        signal(
            db, "upcoming_reset", NOW - HOUR,
            expected_window_start=NOW + 5 * DAY, expected_window_end=NOW + 6 * DAY,
        )
        snap = build_reset_radar_snapshot(db, NOW)
        assert snap["status"] == "announced_upcoming"
        assert snap["active_announcement"]["expected_window_start"] == (NOW + 10 * HOUR).isoformat().replace("+00:00", "Z")
        assert snap["prediction"]["prob_24h"] >= 0.85


def test_reextract_respects_retry_cap_and_does_not_starve_other_signals(
    runner: PipelineRunner, sdk: MagicMock,
) -> None:
    with runner.sessions.begin() as db:
        bad = raw(REPLIES, "Resetting Codex weekly limits first", NOW - 3 * HOUR)
        good = raw(REPLIES, "Resetting Codex weekly limits second", NOW - 2 * HOUR)
        db.add_all([bad, good])
        db.flush()
        db.add_all([
            CodexResetSignal(
                raw_item_id=bad.id, source_id=REPLIES, source_name="X · Tibo", source_url=bad.url,
                published_at=bad.published_at, created_at=NOW - 3 * HOUR, event_type="hint",
                scope="weekly", confidence=0.7, summary_en="old bad", summary_zh="旧1",
                classifier="llm", excerpt="old",
            ),
            CodexResetSignal(
                raw_item_id=good.id, source_id=REPLIES, source_name="X · Tibo", source_url=good.url,
                published_at=good.published_at, created_at=NOW - 2 * HOUR, event_type="hint",
                scope="weekly", confidence=0.7, summary_en="old good", summary_zh="旧2",
                classifier="llm", excerpt="old",
            ),
        ])

    def flaky(**kwargs: object) -> object:
        user_msg = kwargs["messages"][1]["content"]  # type: ignore[index]
        if "first" in user_msg:
            raise llm_client.LLMRequestError("timeout")
        return verdict("confirmed_reset", summary_en="Refreshed second", summary_zh="已刷新第二条")

    sdk.chat.completions.create.side_effect = flaky
    first_try = runner.run_reset_radar(limit=1, max_attempts=2, reextract=True)
    assert first_try.failed == 1 and first_try.processed == 0
    second_try = runner.run_reset_radar(limit=1, max_attempts=2, reextract=True)
    assert second_try.failed == 1 and second_try.processed == 0
    third_try = runner.run_reset_radar(limit=1, max_attempts=2, reextract=True)
    assert third_try.failed == 0 and third_try.processed == 1
    with runner.sessions() as db:
        summaries = {s.summary_en for s in db.scalars(select(CodexResetSignal))}
        assert "Refreshed second" in summaries


def test_distant_announcement_preserves_recent_reset_and_hint_baselines(runner: PipelineRunner) -> None:
    # Recent reset (1h ago) + distant announcement (+5d) keeps 0.05 / 0.10 short-horizon suppression.
    with runner.sessions.begin() as db:
        signal(db, "confirmed_reset", NOW - 25 * HOUR)
        signal(db, "confirmed_reset", NOW - HOUR)
        signal(
            db, "upcoming_reset", NOW - 30 * timedelta(minutes=1),
            expected_window_start=NOW + 5 * DAY, expected_window_end=NOW + 6 * DAY,
        )
        snap = build_reset_radar_snapshot(db, NOW)
        assert snap["status"] == "announced_upcoming"
        assert snap["prediction"]["prob_24h"] == 0.05
        assert snap["prediction"]["prob_48h"] == 0.1

    # Recent hint + distant announcement (+5d) keeps 0.18 / 0.28 hint baseline rather than dropping to 0.
    with runner.sessions.begin() as db:
        db.query(CodexResetSignal).delete()
        signal(db, "hint", NOW - 2 * HOUR)
        signal(
            db, "upcoming_reset", NOW - HOUR,
            expected_window_start=NOW + 5 * DAY, expected_window_end=NOW + 6 * DAY,
        )
        snap2 = build_reset_radar_snapshot(db, NOW)
        assert snap2["status"] == "announced_upcoming"
        assert snap2["prediction"]["prob_24h"] == 0.18
        assert snap2["prediction"]["prob_48h"] == 0.28


def test_radar_only_non_reply_filters_foreign_author_and_reextract_prioritizes_existing(
    runner: PipelineRunner, sdk: MagicMock,
) -> None:
    src = SimpleNamespace(
        id="custom-radar", name="Custom", handle="thsottiaux",
        include_replies=False, include_retweets=False, radar_only=True,
    )
    foreign = {
        "id": "999", "text": "Codex reset", "url": "https://x.com/stranger/status/999",
        "author": {"userName": "stranger"}, "createdAt": NOW.isoformat(),
    }
    assert x._parse_tweet(foreign, src, NOW) is None  # type: ignore[arg-type]

    # Unevaluated new post must not starve refreshing an existing signal under limit=1 in --reextract mode.
    with runner.sessions.begin() as db:
        old = raw(REPLIES, "Resetting Codex weekly limits old", NOW - 5 * HOUR)
        new = raw(REPLIES, "Resetting Codex weekly limits new", NOW - HOUR)
        db.add_all([old, new])
        db.flush()
        old_id = old.id
        db.add(CodexResetSignal(
            raw_item_id=old_id, source_id=REPLIES, source_name="X · Tibo", source_url=old.url,
            published_at=old.published_at, created_at=NOW - 5 * HOUR, event_type="hint",
            scope="weekly", confidence=0.7, summary_en="stale", summary_zh="旧",
            classifier="llm", excerpt="old",
        ))
    sdk.chat.completions.create.return_value = verdict("confirmed_reset", summary_en="Fresh", summary_zh="已刷新")
    res = runner.run_reset_radar(limit=1, reextract=True)
    assert res.processed == 1
    with runner.sessions() as db:
        old_sig = db.scalar(select(CodexResetSignal).where(CodexResetSignal.raw_item_id == old_id))
        assert old_sig is not None and old_sig.summary_en == "Fresh"
