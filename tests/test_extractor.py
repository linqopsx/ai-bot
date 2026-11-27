import hashlib
import logging
from unittest.mock import Mock

import httpx
import pytest

from ai_news_bot.fetchers import extractor


def test_normalizes_and_hashes_equivalent_urls() -> None:
    url = " HTTPS://Example.TEST/News/?b=2&UTM_medium=rss&ref=feed&a=&source=x&fbclid=1&gclid=2&spm=3#fragment "
    canonical = "https://example.test/News?a=&b=2"
    assert extractor.normalize_url(url) == canonical
    assert extractor.hash_url(url) == extractor.hash_url(canonical)
    assert extractor.hash_url(url) == hashlib.sha256(canonical.encode()).hexdigest()
    assert extractor.normalize_url("https://EXAMPLE.test:8443/#home") == "https://example.test:8443/"


def test_cleans_html_and_plain_text() -> None:
    assert extractor.clean_html_to_text("<p>First <b>item</b></p><p>R&amp;D</p>") == "First item R&D"
    assert extractor.clean_html_to_text(" https://example.test/?a=1&amp;b=2 ") == "https://example.test/?a=1&b=2"


def test_extracts_text_from_html() -> None:
    paragraph = ("The research team evaluated the model on a variety of benchmarks. "
                 "Experiments measured accuracy and inference latency using the same hardware.")
    body = f"<html><body><main><article><p>{paragraph}</p></article></main></body></html>"
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body))) as client:
        text = extractor.extract_full_text("https://example.test/article", client)
    assert text is not None
    assert paragraph in text


def test_extraction_error_is_logged_and_returns_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    parse = Mock(side_effect=ValueError("broken document"))
    monkeypatch.setattr(extractor.trafilatura, "extract", parse)

    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text="<p>HTML</p>"))) as client:
        assert extractor.extract_full_text("https://example.test/article", client) is None

    parse.assert_called_once_with("<p>HTML</p>", include_comments=False, include_tables=True)
    assert any("broken document" in record.message and record.levelno == logging.WARNING for record in caplog.records)
