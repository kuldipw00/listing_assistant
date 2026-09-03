from functools import lru_cache
from pathlib import Path

from pydantic import AnyHttpUrl, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    openrouter_api_key: str | None = None
    openrouter_model: str = "openrouter/free"
    database_path: Path = Path("data/listings.db")
    allowed_origins: str = "http://localhost:8000"
    scrape_user_agent: str = "DarListingsResearchBot/1.0 (+contact@example.com)"
    darglobal_start_url: AnyHttpUrl = "https://darglobal.co.uk/projects/apartments"
    wasalt_start_url: AnyHttpUrl = "https://wasalt.sa/en/sale/search?countryId=1&propertyFor=sale&type=residential&project=true"
    log_level: str = "INFO"
    max_request_bytes: int = Field(default=16_384, ge=1_024, le=1_000_000)

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
