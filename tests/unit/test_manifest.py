"""Unit tests for curated manifest loading and domain allowlist enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.config import Settings
from src.ingestion.manifest import (
    AllowlistError,
    ManifestError,
    effective_allowlist,
    is_domain_allowed,
    load_manifest,
    validate_url_allowlist,
)


@pytest.fixture
def project_manifest() -> Path:
    return Path("data/sources.yaml")


def test_project_manifest_loads_five_hdfc_schemes(project_manifest: Path) -> None:
    settings = Settings(_env_file=None, allow_reference_groww=True)
    manifest = load_manifest(project_manifest, settings=settings, active_only=True)

    assert len(manifest.schemes) == 5
    scheme_ids = {s.scheme_id for s in manifest.schemes}
    assert scheme_ids == {
        "hdfc-mid-cap-fund-direct-growth",
        "hdfc-small-cap-fund-direct-growth",
        "hdfc-large-cap-fund-direct-growth",
        "hdfc-silver-etf-fof-direct-growth",
        "hdfc-multi-cap-fund-direct-growth",
    }
    # Corpus is Groww-only for HDFC scheme facts.
    assert len(manifest.sources) == 5
    assert all(src.authority.value == "REFERENCE" for src in manifest.sources)
    assert all("groww.in" in src.url for src in manifest.sources)
    assert "groww.in" in effective_allowlist(manifest, settings)


def test_third_party_blog_url_raises_allowlist_error(tmp_path: Path) -> None:
    manifest_path = tmp_path / "sources.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "allow_reference_groww": False,
                "allowlist_domains": ["hdfcfund.com", "amfiindia.com", "sebi.gov.in"],
                "schemes": [
                    {
                        "scheme_id": "hdfc-mid-cap-fund-direct-growth",
                        "name": "HDFC Mid Cap Fund Direct Growth",
                        "amc": "HDFC Mutual Fund",
                        "factsheet_url": "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct",
                    }
                ],
                "sources": [
                    {
                        "source_id": "blog-spam",
                        "authority": "AMC",
                        "doc_type": "faq",
                        "url": "https://medium.com/@someone/mutual-fund-tips",
                        "parser": "html",
                        "active": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(AllowlistError, match="not allowlisted"):
        load_manifest(manifest_path, settings=Settings(_env_file=None))


def test_lookalike_host_is_rejected() -> None:
    allowlist = frozenset({"hdfcfund.com", "amfiindia.com", "sebi.gov.in"})
    assert is_domain_allowed("hdfcfund.com", allowlist)
    assert is_domain_allowed("www.hdfcfund.com", allowlist)
    assert is_domain_allowed("files.hdfcfund.com", allowlist)
    assert not is_domain_allowed("hdfcfund.com.evil.example", allowlist)
    assert not is_domain_allowed("not-hdfcfund.com", allowlist)

    with pytest.raises(AllowlistError):
        validate_url_allowlist("https://hdfcfund.com.evil.example/sid.pdf", allowlist)


def test_groww_domains_require_toggle(tmp_path: Path) -> None:
    payload = {
        "allow_reference_groww": False,
        "allowlist_domains": ["hdfcfund.com", "amfiindia.com", "sebi.gov.in"],
        "schemes": [
            {
                "scheme_id": "hdfc-mid-cap-fund-direct-growth",
                "name": "HDFC Mid Cap Fund Direct Growth",
                "amc": "HDFC Mutual Fund",
                "factsheet_url": "https://www.hdfcfund.com/mid-cap",
                "reference_url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            }
        ],
        "sources": [
            {
                "source_id": "groww-mid-cap",
                "scheme_id": "hdfc-mid-cap-fund-direct-growth",
                "authority": "REFERENCE",
                "doc_type": "scheme_page",
                "url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
                "parser": "html",
                "active": True,
            }
        ],
    }
    manifest_path = tmp_path / "sources.yaml"
    manifest_path.write_text(yaml.safe_dump(payload), encoding="utf-8")

    with pytest.raises(AllowlistError, match="allow_reference_groww"):
        load_manifest(manifest_path, settings=Settings(_env_file=None, allow_reference_groww=False))

    payload["allow_reference_groww"] = True
    manifest_path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    manifest = load_manifest(
        manifest_path,
        settings=Settings(_env_file=None, allow_reference_groww=True),
    )
    assert "groww.in" in effective_allowlist(manifest, Settings(_env_file=None, allow_reference_groww=True))
    assert len(manifest.sources) == 1


def test_missing_manifest_raises(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="not found"):
        load_manifest(tmp_path / "missing.yaml", settings=Settings(_env_file=None))
