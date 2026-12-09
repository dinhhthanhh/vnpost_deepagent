from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    otel_service_name: str = "template_agent"
    otel_exporter_endpoint: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()
