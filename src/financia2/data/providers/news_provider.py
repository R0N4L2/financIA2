from __future__ import annotations

from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote
import xml.etree.ElementTree as ET

import httpx


class GoogleNewsRSSProvider:
    """News retrieval adapter. Returned text is untrusted content for RAG/agents."""

    def __init__(self, timeout_seconds: float = 15):
        self.timeout = timeout_seconds

    def search(self, query: str, limit: int = 20, language: str = "en-US",
               region: str = "US") -> list[dict]:
        if not query.strip() or not 1 <= limit <= 100:
            raise ValueError("query is required and limit must be 1..100")
        url = ("https://news.google.com/rss/search?q=" + quote(query) +
               f"&hl={quote(language)}&gl={quote(region)}&ceid={quote(region)}:{quote(language.split('-')[0])}")
        response = httpx.get(url, timeout=self.timeout, follow_redirects=True,
                             headers={"User-Agent": "FinancIA2/0.1"})
        response.raise_for_status()
        root = ET.fromstring(response.text)
        results = []
        for item in root.findall(".//item")[:limit]:
            published_raw = item.findtext("pubDate") or ""
            try:
                published = parsedate_to_datetime(published_raw).astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                published = None
            results.append({
                "title": (item.findtext("title") or "").strip(),
                "url": (item.findtext("link") or "").strip(),
                "source": ((item.findtext("source") or "").strip()),
                "published_at": published,
                "published_at_raw": published_raw,
                "query": query,
                "provider": "google_news_rss",
            })
        return results
