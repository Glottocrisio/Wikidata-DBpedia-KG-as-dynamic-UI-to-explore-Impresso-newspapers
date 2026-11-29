"""Central configuration, read from environment variables (or a .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # optional dependency
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

# The Impresso *dev* Datalab. The token is generated at
# https://dev.impresso-project.ch/datalab/token and is only valid for this host.
DEV_DATALAB_URL = "https://dev.impresso-project.ch/datalab/"
DEV_PUBLIC_API_URL = "https://dev.impresso-project.ch/public-api/v1"


@dataclass
class Settings:
    impresso_api_url: str = field(
        default_factory=lambda: os.getenv("IMPRESSO_API_URL", DEV_PUBLIC_API_URL)
    )
    impresso_token: str | None = field(default_factory=lambda: os.getenv("IMPRESSO_TOKEN"))

    anthropic_api_key: str | None = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY"))
    claude_model: str = field(default_factory=lambda: os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"))

    dbpedia_endpoint: str = field(
        default_factory=lambda: os.getenv("DBPEDIA_ENDPOINT", "https://dbpedia.org/sparql")
    )

    # Only articles whose OCR quality is strictly above this value enter the knowledge graph.
    min_ocr_quality: float = field(default_factory=lambda: float(os.getenv("MIN_OCR_QUALITY", "0.9")))

    cache_dir: Path = field(
        default_factory=lambda: Path(os.getenv("IKG_CACHE_DIR", Path.home() / ".cache" / "impresso_kg"))
    )


def get_settings() -> Settings:
    s = Settings()
    s.cache_dir.mkdir(parents=True, exist_ok=True)
    return s
