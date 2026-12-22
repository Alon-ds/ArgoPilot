"""All deployment-dependent settings of the agent-service."""

from pydantic import AnyHttpUrl, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    registry_url: AnyHttpUrl
    planner_url: AnyHttpUrl
    upstream_timeout_seconds: float = Field(default=5, gt=0, allow_inf_nan=False)
    # Conversations (LangGraph checkpoints), plan adjustments and escalations live here.
    agent_database_url: str = "sqlite:///agent.db"
    bedrock_model_id: str = "amazon.nova-pro-v1:0"
    aws_region: str = "us-east-1"
    # Largest adjustment the agent may save without an agronomist, in percent.
    max_adjustment_percent: float = Field(default=30, gt=0, le=100)
    # Tracing is on only when both keys are set. The keys come from the environment, never from code.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "http://127.0.0.1:3100"
    langfuse_environment: str = "production"
