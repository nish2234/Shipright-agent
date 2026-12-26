from functools import lru_cache
from pathlib import Path
from typing import Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Required unless DEMO_MODE: Supabase session-pooler URL (docs/DATABASE.md).
    database_url: str = ""
    # DEMO_MODE=1: in-memory business data + case store seeded with the demo personas (no DB, no
    # business-api); real Gemini. See agent.devtools.demo. Data resets on restart.
    demo_mode: bool = False
    service_api_key: str = ""
    admin_api_key: str = ""
    business_api_url: str = "http://localhost:8000"
    business_api_timeout_s: float = 10.0

    google_api_key: str = ""
    gemini_lite_model: str = "gemini-3.5-flash-lite"
    gemini_model: str = "gemini-3.5-flash-lite"

    tenants_dir: Path = Path(__file__).resolve().parents[4] / "tenants"
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    # ---------- RAG (docs/ARCHITECTURE.md §6) ----------
    # Embeddings: Gemini API (GOOGLE_API_KEY), truncated to kb.models.EMBED_DIM (768) and L2-normalised.
    embedding_model: str = "gemini-embedding-001"
    embedding_batch_size: int = 50  # texts per embed_content call
    embedding_timeout_s: float = 30.0
    embedding_max_retries: int = 5  # on 429 / 5xx, exponential backoff
    # Rerank: local cross-encoder. `make models-download` fills the cache once, then it runs offline.
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    fastembed_cache_dir: Path = Path(__file__).resolve().parents[4] / ".fastembed_cache"
    fastembed_offline: bool = True  # never download models at runtime
    rag_candidates: int = 20  # per query, per method (vector / keyword)
    rag_rerank_pool: int = 20  # fused candidates sent to the cross-encoder
    rag_top_k: int = 5

    @model_validator(mode="after")
    def _database_url_required(self) -> Self:
        if not self.database_url and not self.demo_mode:
            raise ValueError("DATABASE_URL is required (or set DEMO_MODE=1 to run on in-memory demo data)")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
