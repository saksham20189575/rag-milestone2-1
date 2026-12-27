"""Load and validate the curated source manifest against the domain allowlist."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import yaml

from src.config import GROWW_REFERENCE_DOMAINS, Settings, get_settings
from src.schemas import SourceEntry, SourceManifest

__all__ = [
    "AllowlistError",
    "ManifestError",
    "effective_allowlist",
    "is_domain_allowed",
    "load_manifest",
    "validate_url_allowlist",
]


class ManifestError(ValueError):
    """Raised when the manifest file is missing, malformed, or semantically invalid."""


class AllowlistError(ManifestError):
    """Raised when a URL hostname is not on the active domain allowlist."""


def is_domain_allowed(hostname: str | None, allowlist: frozenset[str] | set[str]) -> bool:
    """Return True if *hostname* exactly matches or is a subdomain of an allowlisted host.

    Uses suffix matching against the full hostname (never a raw substring), so
    lookalikes such as ``hdfcfund.com.evil.example`` are rejected (ING-02).
    """
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    if not host:
        return False
    for allowed in allowlist:
        allowed_host = allowed.strip().lower().rstrip(".")
        if not allowed_host:
            continue
        if host == allowed_host or host.endswith("." + allowed_host):
            return True
    return False


def effective_allowlist(
    manifest: SourceManifest,
    settings: Settings | None = None,
) -> frozenset[str]:
    """Combine manifest allowlist with Groww domains when the toggle is enabled."""
    cfg = settings or get_settings()
    domains = {d.strip().lower() for d in manifest.allowlist_domains if d.strip()}
    groww_enabled = bool(manifest.allow_reference_groww or cfg.allow_reference_groww)
    if groww_enabled:
        domains.update(GROWW_REFERENCE_DOMAINS)
    return frozenset(domains)


def validate_url_allowlist(url: str, allowlist: frozenset[str] | set[str]) -> str:
    """Parse *url* and raise :class:`AllowlistError` if its hostname is unapproved."""
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise AllowlistError(f"URL must use https:// scheme: {url!r}")
    hostname = parsed.hostname
    if not is_domain_allowed(hostname, allowlist):
        raise AllowlistError(
            f"Domain not allowlisted for ingestion/citation: {hostname!r} (url={url!r})"
        )
    return url


def load_manifest(
    path: Path | str | None = None,
    *,
    settings: Settings | None = None,
    active_only: bool = True,
) -> SourceManifest:
    """Load ``data/sources.yaml``, validate schemas, and enforce the domain allowlist.

    Parameters
    ----------
    path:
        Manifest path. Defaults to ``settings.manifest_path``.
    settings:
        Optional settings override (also supplies ``allow_reference_groww``).
    active_only:
        When True (default), inactive source rows are dropped from the returned
        manifest after allowlist validation of *active* URLs and scheme factsheets.
    """
    cfg = settings or get_settings()
    manifest_path = Path(path) if path is not None else Path(cfg.manifest_path)
    if not manifest_path.is_file():
        raise ManifestError(f"Manifest file not found: {manifest_path}")

    try:
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ManifestError(f"Invalid YAML in manifest: {manifest_path}") from exc

    if not isinstance(raw, dict):
        raise ManifestError("Manifest root must be a mapping.")

    try:
        manifest = SourceManifest.model_validate(raw)
    except Exception as exc:  # pydantic ValidationError
        raise ManifestError(f"Manifest schema validation failed: {exc}") from exc

    allowlist = effective_allowlist(manifest, cfg)
    groww_enabled = bool(manifest.allow_reference_groww or cfg.allow_reference_groww)

    # Scheme factsheet URLs must always be allowlisted (used for performance redirects).
    for scheme in manifest.schemes:
        validate_url_allowlist(scheme.factsheet_url, allowlist)
        if scheme.reference_url and groww_enabled:
            validate_url_allowlist(scheme.reference_url, allowlist)

    # Active sources must pass the allowlist; inactive Groww rows are skipped when
    # Groww is disabled so the default corpus stays official-only.
    checked_sources: list[SourceEntry] = []
    for source in manifest.sources:
        if not source.active:
            if not active_only:
                checked_sources.append(source)
            continue
        if source.authority.value == "REFERENCE" and not groww_enabled:
            raise AllowlistError(
                f"Active REFERENCE source '{source.source_id}' requires "
                "allow_reference_groww=true."
            )
        validate_url_allowlist(source.url, allowlist)
        checked_sources.append(source)

    if active_only:
        return manifest.model_copy(update={"sources": checked_sources})
    return manifest
