"""The Bedrock adapter (with a fake boto3 client), the app factory and the settings."""

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError, NoCredentialsError
from pydantic import ValidationError

import main
import model as model_module
from config import Settings
from model import BedrockModel, ModelUnavailable
from store import make_engine


def settings(**kwargs):
    return Settings(_env_file=None, registry_url="http://registry", planner_url="http://planner", **kwargs)


def test_bedrock_request_has_the_system_prompt_tools_and_forced_choice():
    client = MagicMock()
    client.converse.return_value = {"output": {"message": {"role": "assistant", "content": []}}}
    with patch.object(model_module.boto3, "client", return_value=client) as factory:
        message = BedrockModel(settings(aws_region="eu-west-1")).converse(
            "system text", [{"role": "user", "content": []}], [{"toolSpec": {}}], {"tool": {"name": "x"}})
    factory.assert_called_once_with("bedrock-runtime", region_name="eu-west-1")
    assert message == {"role": "assistant", "content": []}
    request = client.converse.call_args.kwargs
    assert request["modelId"] == "amazon.nova-pro-v1:0"
    assert request["system"] == [{"text": "system text"}]
    assert request["toolConfig"] == {"tools": [{"toolSpec": {}}], "toolChoice": {"tool": {"name": "x"}}}


def test_bedrock_request_without_tools_has_no_tool_config():
    client = MagicMock()
    client.converse.return_value = {"output": {"message": {"role": "assistant", "content": []}}}
    with patch.object(model_module.boto3, "client", return_value=client):
        BedrockModel(settings()).converse("s", [])
        BedrockModel(settings()).converse("s", [], [{"toolSpec": {}}])
    first, second = (call.kwargs for call in client.converse.call_args_list)
    assert "toolConfig" not in first
    assert second["toolConfig"] == {"tools": [{"toolSpec": {}}]}  # no choice forced


@pytest.mark.parametrize("error", [
    NoCredentialsError(),
    ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "Converse"),
])
def test_bedrock_failures_become_model_unavailable(error):
    with patch.object(model_module.boto3, "client", side_effect=error), pytest.raises(ModelUnavailable):
        BedrockModel(settings()).converse("s", [])


def test_app_factory_reads_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("REGISTRY_URL", "http://registry")
    monkeypatch.setenv("PLANNER_URL", "http://planner")
    assert main.app().title == "AgroPilot agent-service"


def test_settings_defaults_and_validation():
    assert settings().max_adjustment_percent == 30 and settings().agent_database_url == "sqlite:///agent.db"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, registry_url="not a url", planner_url="http://planner")
    with pytest.raises(ValidationError):
        settings(max_adjustment_percent=0)


def test_postgres_urls_use_the_psycopg_driver():
    engine = make_engine("postgresql://agent:secret@127.0.0.1:5432/agent")
    assert engine.url.drivername == "postgresql+psycopg"
