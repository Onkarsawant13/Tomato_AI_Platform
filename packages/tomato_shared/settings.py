from decimal import Decimal
from functools import lru_cache

from pydantic import Field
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
    usd_to_inr_rate: Decimal = Decimal("84.0")
    budget_period: str = "monthly"
    default_max_output_tokens: int = Field(default=1024, gt=0, le=32768)
    max_output_tokens_cap: int = Field(default=4096, gt=0, le=32768)
    embeddings_model_path: str = "sentence-transformers/all-MiniLM-L6-v2"
    cache_enabled: bool = True
    cache_similarity_threshold: float = Field(default=0.92, ge=0.0, le=1.0)
    cache_ttl_seconds: int = Field(default=3600, gt=0)
    enable_eval_hooks: bool = False
    admin_api_key: str | None = None
    api_key_pepper: str = ""
    hackathon_demo_api_key: str | None = None
    gateway_internal_url: str = "http://gateway:8000"
    demo_key_per_ip_hourly_limit: int = Field(default=2, ge=1, le=100)
    demo_key_global_daily_limit: int = Field(default=50, ge=1, le=1000)
    demo_chat_per_ip_rpm: int = Field(default=5, ge=1, le=60)
    demo_chat_global_hourly_limit: int = Field(default=60, ge=1, le=1000)
    demo_max_output_tokens: int = Field(default=256, ge=16, le=512)
    demo_key_ttl_hours: int = Field(default=24, ge=1, le=168)
    provider_max_retries: int = Field(default=1, ge=0, le=10)
    provider_timeout_seconds: float = Field(default=35.0, gt=0)
    gemini_provider_timeout_seconds: float = Field(default=35.0, gt=0)
    groq_provider_timeout_seconds: float = Field(default=35.0, gt=0)
    request_deadline_seconds: float = Field(default=90.0, gt=0)
    retry_backoff_base_seconds: float = Field(default=0.15, ge=0)
    retry_backoff_max_seconds: float = Field(default=2.0, ge=0)
    circuit_breaker_failure_threshold: int = Field(default=3, ge=1)
    circuit_breaker_cooldown_seconds: float = Field(default=30.0, ge=0)
    circuit_breaker_half_open_probes: int = Field(default=1, ge=1)
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
