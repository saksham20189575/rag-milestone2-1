"""Unit tests for allowlisted fetching, redirects, hashing, and raw cache."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from src.config import Settings
from src.ingestion.fetcher import FetchError, Fetcher, content_sha256, detect_content_type
from src.ingestion.manifest import AllowlistError
from src.schemas import DocType, ParserType, SourceAuthority, SourceEntry


def _source(url: str = "https://www.hdfcfund.com/schemes/mid-cap") -> SourceEntry:
    return SourceEntry(
        source_id="hdfc-mid-cap-scheme-page",
        scheme_id="hdfc-mid-cap-fund-direct-growth",
        authority=SourceAuthority.AMC,
        doc_type=DocType.SCHEME_PAGE,
        topics=["expense_ratio"],
        url=url,
        parser=ParserType.HTML,
    )


def test_detect_content_type_html_and_pdf() -> None:
    assert (
        detect_content_type(
            url="https://www.hdfcfund.com/x",
            content_type_header="text/html; charset=utf-8",
            content=b"<!DOCTYPE html><html></html>",
        )
        == "html"
    )
    assert (
        detect_content_type(
            url="https://files.hdfcfund.com/a.pdf",
            content_type_header="application/pdf",
            content=b"%PDF-1.4 fake",
        )
        == "pdf"
    )


def test_fetch_caches_snapshot_and_reuses_hash(tmp_path: Path) -> None:
    html = b"<html><body><h1>HDFC Mid Cap</h1><p>Expense ratio 0.73%</p></body></html>"
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, content=html, headers={"content-type": "text/html"}, request=request)

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, follow_redirects=True)
    settings = Settings(_env_file=None, raw_data_dir=tmp_path / "raw")
    allowlist = frozenset({"hdfcfund.com"})

    with Fetcher(allowlist=allowlist, settings=settings, raw_dir=tmp_path / "raw", client=client) as fetcher:
        first = fetcher.fetch(_source(), use_cache=False)
        second = fetcher.fetch(_source(), use_cache=True)

    assert first.from_cache is False
    assert second.from_cache is True
    assert first.content_hash == content_sha256(html)
    assert second.content_hash == first.content_hash
    assert calls["n"] == 1
    assert Path(first.cache_path).is_file()


def test_redirect_to_non_allowlisted_domain_is_rejected(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.hdfcfund.com":
            return httpx.Response(
                302,
                headers={"location": "https://evil.example/phish"},
                request=request,
            )
        return httpx.Response(200, content=b"<html>nope</html>", request=request)

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, follow_redirects=True)
    settings = Settings(_env_file=None, raw_data_dir=tmp_path / "raw")

    with Fetcher(
        allowlist=frozenset({"hdfcfund.com"}),
        settings=settings,
        raw_dir=tmp_path / "raw",
        client=client,
        max_retries=1,
    ) as fetcher:
        with pytest.raises(AllowlistError):
            fetcher.fetch(_source(), use_cache=False)


def test_http_error_raises_fetch_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=b"missing", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    with Fetcher(
        allowlist=frozenset({"hdfcfund.com"}),
        settings=Settings(_env_file=None),
        raw_dir=tmp_path / "raw",
        client=client,
        max_retries=1,
    ) as fetcher:
        with pytest.raises(FetchError, match="HTTP 404"):
            fetcher.fetch(_source(), use_cache=False)
