from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str  # required: Supabase session-pooler URL (docs/DATABASE.md)
    service_api_key: str = ""  # empty = auth disabled (local dev / tests)
    admin_api_key: str = ""

    carrier_api_url: str = "http://localhost:8001"
    carrier_timeout_s: float = 2.0  # live tracking refresh; on timeout serve cached + X-Shipment-Stale

    # Empty = no SMTP delivery; emails are still recorded in biz.emails_outbox (the source of truth).
    smtp_host: str = ""
    smtp_port: int = 1025
    smtp_from: str = "support@shipright.local"

    seed: int = 42  # Faker/random seed for the base dataset


@lru_cache
def get_settings() -> Settings:
    return Settings()
