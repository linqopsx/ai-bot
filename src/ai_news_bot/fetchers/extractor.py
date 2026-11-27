import hashlib
import logging
from html import unescape
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import trafilatura
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)
TRACKING_PARAMS = {"ref", "source", "fbclid", "gclid", "spm"}


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
        if name.lower() not in TRACKING_PARAMS and not name.lower().startswith("utm_")
    ]
    userinfo, separator, host_port = parts.netloc.rpartition("@")
    netloc = userinfo + separator + host_port.lower()
    path = parts.path.rstrip("/") or parts.path
    return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(sorted(query)), ""))


def hash_url(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


def clean_html_to_text(html: str) -> str:
    if "<" not in html:
        return unescape(html).strip()
    return BeautifulSoup(html, "html.parser").get_text(" ", strip=True)


def extract_full_text(url: str, client: httpx.Client) -> str | None:
    try:
        response = client.get(url)
        response.raise_for_status()
        return trafilatura.extract(response.text, include_comments=False, include_tables=True)
    except Exception as exc:
        logger.warning("Could not extract article at %s: %s", url, exc)
        return None
