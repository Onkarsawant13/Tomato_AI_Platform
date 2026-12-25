from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str = "postgresql+asyncpg://tomato:tomato_dev_only@localhost:5432/tomato"
    redis_url: str = "redis://localhost:6379/0"
    gemini_api_key: str | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_input_reference_price_per_million_usd: float = 0.30
    gemini_output_reference_price_per_million_usd: float = 2.50
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "openai/gpt-oss-20b"
    groq_input_reference_price_per_million_usd: float = 0.17
    groq_output_reference_price_per_million_usd: float = 0.36
    reference_price_as_of: str = "2026-12-25"
    embeddings_model_path: str = "sentence-transformers/all-MiniLM-L6-v2"
    enable_eval_hooks: bool = False
    admin_api_key: str | None = None
    api_key_pepper: str = ""
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
