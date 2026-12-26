from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str  # required: Supabase session-pooler URL (docs/DATABASE.md)
    service_api_key: str = ""
    admin_api_key: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
