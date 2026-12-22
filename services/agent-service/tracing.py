"""Optional Langfuse tracing. Off unless both keys are set; a tracing failure never fails a chat."""

import logging
from uuid import UUID

from config import Settings

log = logging.getLogger("agent.tracing")


class Tracer:
    def __init__(self, settings: Settings):
        self.client = None
        if not (settings.langfuse_public_key and settings.langfuse_secret_key):
            return
        try:
            from langfuse import Langfuse

            self.client = Langfuse(public_key=settings.langfuse_public_key,
                                   secret_key=settings.langfuse_secret_key,
                                   base_url=settings.langfuse_host,
                                   environment=settings.langfuse_environment)
            self.public_key = settings.langfuse_public_key
        except Exception:  # noqa: BLE001 - observability must not stop the service from starting
            log.exception("Langfuse could not start; tracing is off")
            self.client = None

    def config(self, base: dict, farm_id: UUID, thread_id: UUID, name: str) -> dict:
        """The graph config with a Langfuse callback; the conversation is the Langfuse session."""
        if self.client is None:
            return base
        try:
            from langfuse.langchain import CallbackHandler

            handler = CallbackHandler(public_key=self.public_key)
        except Exception:  # noqa: BLE001
            log.exception("Langfuse callback failed; this request is not traced")
            return base
        return {**base, "callbacks": [handler], "run_name": name,
                "metadata": {"langfuse_session_id": str(thread_id), "langfuse_user_id": str(farm_id),
                             "langfuse_tags": ["agent-service"]}}

    def close(self) -> None:
        if self.client is not None:
            self.client.shutdown()
