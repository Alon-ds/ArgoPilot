"""The language model behind a small interface, so the graph runs without one in tests."""

from typing import Protocol

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from config import Settings


class ModelUnavailable(Exception):
    pass


class Model(Protocol):
    def converse(self, system: str, messages: list[dict], tools: list[dict] | None = None,
                 tool_choice: dict | None = None) -> dict:
        """Return the assistant message in Bedrock's format: {"role", "content": [blocks]}."""


class BedrockModel:
    def __init__(self, settings: Settings):
        self.settings = settings

    def converse(self, system, messages, tools=None, tool_choice=None):
        request = {
            "modelId": self.settings.bedrock_model_id,
            "system": [{"text": system}],
            "messages": messages,
        }
        if tools:
            request["toolConfig"] = {"tools": tools}
            if tool_choice:
                request["toolConfig"]["toolChoice"] = tool_choice
        try:
            # Created per call, never at import time: credentials are read when used.
            client = boto3.client("bedrock-runtime", region_name=self.settings.aws_region)
            return client.converse(**request)["output"]["message"]
        except (BotoCoreError, ClientError) as error:
            raise ModelUnavailable(str(error)) from error
