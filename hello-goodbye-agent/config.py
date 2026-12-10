from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    llm_base_url: str
    llm_api_key: str = ""
    model_name: str
    agent_name: str
    agent_url: str
    default_temperature: float
    default_top_k: int | None = None
    default_top_p: float | None = None
    default_min_p: float | None = None
    default_presence_penalty: float | None = None
    default_frequency_penalty: float | None = None
    default_repetition_penalty: float | None = None
    default_reasoning_effort: str
    remote_agent_urls: list[str] = []
    default_allowed_agents: list[str] = []
    mcp_config_file: str = ".mcp.json"
    terminology_file: str = "terminology.json"
    mlflow_tracking_uri: str = ""
    system_prompt_ref: str = ""
    system_prompt_cache_ttl: str = ""
    otel_service_name: str = "template_agent"
    otel_exporter_endpoint: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()
