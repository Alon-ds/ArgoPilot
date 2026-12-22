"""Langfuse tracing is optional and can never break a chat."""

from unittest.mock import patch
from uuid import uuid4

from config import Settings
from conftest import FakeModel
from test_agent import HEADERS, chat, classify, text
from tracing import Tracer


def settings(**kwargs):
    return Settings(_env_file=None, registry_url="http://registry", planner_url="http://planner", **kwargs)


# Nothing listens here, so no trace ever leaves the test machine.
KEYS = {"langfuse_public_key": "pk-test", "langfuse_secret_key": "sk-test", "langfuse_host": "http://127.0.0.1:9"}


def test_off_without_both_keys():
    for partial in ({}, {"langfuse_public_key": "pk"}, {"langfuse_secret_key": "sk"}):
        tracer = Tracer(settings(**partial))
        base = {"configurable": {"thread_id": "t"}}
        assert tracer.config(base, uuid4(), uuid4(), "chat") is base
        tracer.close()


def test_on_adds_a_callback_and_names_the_session_and_farm():
    tracer = Tracer(settings(**KEYS))
    farm, thread = uuid4(), uuid4()
    config = tracer.config({"configurable": {"thread_id": "t"}}, farm, thread, "chat")
    assert config["configurable"] == {"thread_id": "t"}
    assert len(config["callbacks"]) == 1 and config["run_name"] == "chat"
    assert config["metadata"]["langfuse_session_id"] == str(thread)
    assert config["metadata"]["langfuse_user_id"] == str(farm)
    tracer.close()


def test_a_langfuse_that_cannot_start_leaves_tracing_off():
    with patch("langfuse.Langfuse", side_effect=RuntimeError("bad config")):
        tracer = Tracer(settings(**KEYS))
    assert tracer.client is None
    base = {"configurable": {}}
    assert tracer.config(base, uuid4(), uuid4(), "chat") is base


def test_a_failing_callback_means_an_untraced_request_not_an_error():
    tracer = Tracer(settings(**KEYS))
    base = {"configurable": {}}
    with patch("langfuse.langchain.CallbackHandler", side_effect=RuntimeError("boom")):
        assert tracer.config(base, uuid4(), uuid4(), "chat") is base
    tracer.close()


def test_chat_works_with_tracing_on_and_langfuse_unreachable(make_client):
    model = FakeModel(triage=[classify()], agent=[text("Water 30 minutes.")])
    client = make_client(model, **KEYS)
    response = chat(client, "how long today?", headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "Water 30 minutes."
