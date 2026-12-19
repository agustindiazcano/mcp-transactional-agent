from pydantic_settings import BaseSettings, SettingsConfigDict


class DashboardSettings(BaseSettings):
    GATEWAY_URL: str = "http://localhost:8000"
    # Sent as X-API-Key to the gateway's read API (same value as the gateway's).
    GATEWAY_READ_API_KEY: str = ""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = DashboardSettings()
