"""HTTP/PDF fetcher with retries, allowlist-safe redirects, and raw caching."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

import httpx

from src.config import Settings, get_settings
from src.ingestion.manifest import AllowlistError, is_domain_allowed
from src.schemas import FetchResult, SourceEntry

__all__ = [
    "FetchError",
    "Fetcher",
    "content_sha256",
    "detect_content_type",
]

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
_TRANSIENT_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
_SAFE_SOURCE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")


class FetchError(RuntimeError):
    """Raised when a source cannot be fetched after retries or fails validation."""


def content_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def detect_content_type(
    *,
    url: str,
    content_type_header: str | None,
    content: bytes,
) -> str:
    """Classify payload as ``html``, ``pdf``, or ``other``."""
    if content[:4] == b"%PDF":
        return "pdf"
    header = (content_type_header or "").lower()
    path = urlsplit(url).path.lower()
    if "application/pdf" in header or path.endswith(".pdf"):
        return "pdf"
    if (
        "text/html" in header
        or "application/xhtml" in header
        or path.endswith((".html", ".htm"))
        or content.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html"))
    ):
        return "html"
    return "other"


def _today_iso(timezone_name: str) -> str:
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(timezone_name)).date().isoformat()


def _safe_filename(source_id: str, content_type: str) -> str:
    stem = _SAFE_SOURCE_ID_RE.sub("_", source_id).strip("._") or "source"
    ext = {"html": ".html", "pdf": ".pdf"}.get(content_type, ".bin")
    return f"{stem}{ext}"


class Fetcher:
    """Fetch allowlisted HTML/PDF documents and cache raw bytes under ``data/raw/``."""

    def __init__(
        self,
        *,
        allowlist: frozenset[str],
        settings: Settings | None = None,
        raw_dir: Path | None = None,
        timeout: float = 30.0,
        max_retries: int = 3,
        user_agent: str = DEFAULT_USER_AGENT,
        min_bytes: int = 64,
        client: httpx.Client | None = None,
    ) -> None:
        self.allowlist = allowlist
        self.settings = settings or get_settings()
        self.raw_dir = Path(raw_dir) if raw_dir is not None else Path(self.settings.raw_data_dir)
        self.timeout = timeout
        self.max_retries = max_retries
        self.user_agent = user_agent
        self.min_bytes = min_bytes
        self._client = client
        self._owns_client = client is None

    def __enter__(self) -> Self:
        if self._client is None:
            self._client = httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(self.timeout),
                headers={"User-Agent": self.user_agent, "Accept": "*/*"},
            )
            self._owns_client = True
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()
            self._client = None

    def fetch(self, source: SourceEntry, *, use_cache: bool = True) -> FetchResult:
        """Download *source* (or reuse an unchanged cached snapshot)."""
        validate_request_url = source.url
        self._assert_url_allowed(validate_request_url)

        cache_meta = self._cache_paths(source.source_id)
        if use_cache and cache_meta["payload"].is_file() and cache_meta["meta"].is_file():
            cached = self._read_cache(source, cache_meta)
            if cached is not None:
                logger.info("Using cached snapshot for %s", source.source_id)
                return cached

        response = self._get_with_retries(source.url)
        self._assert_redirect_chain_allowed(response)
        final_url = str(response.url)
        self._assert_url_allowed(final_url)

        content = response.content
        if len(content) < self.min_bytes:
            raise FetchError(
                f"Fetched content for '{source.source_id}' is below minimum size "
                f"({len(content)} < {self.min_bytes} bytes)."
            )

        content_type = detect_content_type(
            url=final_url,
            content_type_header=response.headers.get("content-type"),
            content=content,
        )
        if source.parser.value == "pdf" and content_type != "pdf":
            raise FetchError(
                f"Expected PDF for '{source.source_id}' but detected content_type={content_type!r}."
            )
        if source.parser.value == "html" and content_type == "pdf":
            raise FetchError(
                f"Expected HTML for '{source.source_id}' but received a PDF payload."
            )

        fetched_at = _today_iso(self.settings.footer_timezone)
        digest = content_sha256(content)
        cache_path = self._write_cache(
            source_id=source.source_id,
            content=content,
            content_type=content_type,
            url=source.url,
            final_url=final_url,
            content_hash=digest,
            fetched_at=fetched_at,
        )

        return FetchResult(
            source_id=source.source_id,
            url=source.url,
            final_url=final_url,
            content_type=content_type if content_type in {"html", "pdf"} else "other",
            content_hash=digest,
            fetched_at=fetched_at,
            cache_path=str(cache_path),
            byte_size=len(content),
            from_cache=False,
        )

    def read_bytes(self, result: FetchResult) -> bytes:
        path = Path(result.cache_path)
        if not path.is_file():
            raise FetchError(f"Cached payload missing: {path}")
        return path.read_bytes()

    def _get_with_retries(self, url: str) -> httpx.Response:
        if self._client is None:
            self.__enter__()
        assert self._client is not None

        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self._client.get(url)
                if response.status_code in _TRANSIENT_STATUS:
                    raise FetchError(
                        f"Transient HTTP {response.status_code} for {url} "
                        f"(attempt {attempt}/{self.max_retries})"
                    )
                if response.status_code >= 400:
                    raise FetchError(f"HTTP {response.status_code} fetching {url}")
                return response
            except (httpx.TimeoutException, httpx.TransportError, FetchError) as exc:
                last_error = exc
                logger.warning(
                    "Fetch attempt %s/%s failed for %s: %s",
                    attempt,
                    self.max_retries,
                    url,
                    exc,
                )
        raise FetchError(f"Failed to fetch {url} after {self.max_retries} attempts: {last_error}")

    def _assert_url_allowed(self, url: str) -> None:
        parsed = urlsplit(url)
        if parsed.scheme != "https":
            raise AllowlistError(f"URL must use https:// scheme: {url!r}")
        if not is_domain_allowed(parsed.hostname, self.allowlist):
            raise AllowlistError(
                f"Domain not allowlisted for ingestion/citation: {parsed.hostname!r} (url={url!r})"
            )

    def _assert_redirect_chain_allowed(self, response: httpx.Response) -> None:
        """Validate every hop in the redirect history (ING-01)."""
        for hop in response.history:
            self._assert_url_allowed(str(hop.url))
        self._assert_url_allowed(str(response.url))

    def _cache_paths(self, source_id: str) -> dict[str, Path]:
        source_dir = self.raw_dir / _SAFE_SOURCE_ID_RE.sub("_", source_id)
        return {
            "dir": source_dir,
            "payload": source_dir / "content.bin",
            "meta": source_dir / "meta.txt",
        }

    def _write_cache(
        self,
        *,
        source_id: str,
        content: bytes,
        content_type: str,
        url: str,
        final_url: str,
        content_hash: str,
        fetched_at: str,
    ) -> Path:
        paths = self._cache_paths(source_id)
        paths["dir"].mkdir(parents=True, exist_ok=True)
        # Prefer typed filename alongside the stable content.bin pointer used for reloads.
        typed = paths["dir"] / _safe_filename(source_id, content_type)
        typed.write_bytes(content)
        paths["payload"].write_bytes(content)
        paths["meta"].write_text(
            "\n".join(
                [
                    f"source_id={source_id}",
                    f"url={url}",
                    f"final_url={final_url}",
                    f"content_type={content_type}",
                    f"content_hash={content_hash}",
                    f"fetched_at={fetched_at}",
                    f"byte_size={len(content)}",
                    f"typed_path={typed.name}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        return typed

    def _read_cache(self, source: SourceEntry, paths: dict[str, Path]) -> FetchResult | None:
        meta: dict[str, str] = {}
        for line in paths["meta"].read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                meta[key] = value
        if meta.get("url") != source.url:
            return None
        content = paths["payload"].read_bytes()
        digest = meta.get("content_hash") or content_sha256(content)
        content_type = meta.get("content_type", "other")
        typed_name = meta.get("typed_path")
        cache_path = paths["dir"] / typed_name if typed_name else paths["payload"]
        if not cache_path.is_file():
            cache_path = paths["payload"]
        return FetchResult(
            source_id=source.source_id,
            url=source.url,
            final_url=meta.get("final_url", source.url),
            content_type=content_type if content_type in {"html", "pdf"} else "other",
            content_hash=digest,
            fetched_at=meta.get("fetched_at") or _today_iso(self.settings.footer_timezone),
            cache_path=str(cache_path),
            byte_size=len(content),
            from_cache=True,
        )
