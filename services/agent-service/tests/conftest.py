"""Fakes for the language model and the upstream services. No test needs AWS or a network."""

import json
import os
import uuid
from itertools import count

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy import text as sql
from sqlalchemy.engine import make_url

os.environ.setdefault("REGISTRY_URL", "http://registry")
os.environ.setdefault("PLANNER_URL", "http://planner")

from config import Settings  # noqa: E402
from main import create_app  # noqa: E402

FARM = "11111111-1111-1111-1111-111111111111"
OTHER_FARM = "22222222-2222-2222-2222-222222222222"
NORTH = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
EAST = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
STRANGER = "cccccccc-cccc-cccc-cccc-cccccccccccc"  # a plot of another farm
HEADERS = {"X-Farm-Id": FARM}

_ids = count(1)


def text(value: str) -> dict:
    return {"role": "assistant", "content": [{"text": value}]}


def call(name: str, **arguments) -> dict:
    return {"role": "assistant", "content": [
        {"toolUse": {"toolUseId": f"t{next(_ids)}", "name": name, "input": arguments}}]}


def classify(route="agent", urgency="normal", reason="a question") -> dict:
    return call("classify", route=route, urgency=urgency, reason=reason)


class FakeModel:
    """Scripted replies. Triage calls (forced tool choice) and agent calls use separate queues."""

    def __init__(self, triage=(), agent=()):
        self.triage = list(triage)
        self.agent = list(agent)
        self.requests = []

    def converse(self, system, messages, tools=None, tool_choice=None):
        self.requests.append({"system": system, "messages": json.loads(json.dumps(messages)),
                              "tools": tools, "tool_choice": tool_choice})
        queue = self.triage if tool_choice else self.agent
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class Upstream:
    """Registry and planner in one MockTransport, recording every request."""

    def __init__(self):
        self.requests = []
        self.fail = set()          # path prefixes that answer 500
        self.emitter_status = 200
        self.farm_exists = True
        self.plan_minutes = 248
        self.garble_plots = False  # answer the plot list with something that is not a list

    def plan(self):
        return {"plot_id": NORTH, "days": [
            {"date": f"2026-12-2{i}", "run_minutes": self.plan_minutes, "litres": 1000, "stale": False}
            for i in range(3)]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if any(path.startswith(prefix) for prefix in self.fail):
            return httpx.Response(500, json={})
        if path.startswith("/v1/farms/"):
            return httpx.Response(200 if self.farm_exists else 404, json={"id": FARM, "name": "Negev"})
        if path == "/v1/plots" and self.garble_plots:
            return httpx.Response(200, json={"not": "a list"})
        if path == "/v1/plots":
            return httpx.Response(200, json=[
                {"id": NORTH, "farm_id": FARM, "name": "North block"},
                {"id": EAST, "farm_id": FARM, "name": "East block"},
                {"id": STRANGER, "farm_id": OTHER_FARM, "name": "Not yours"}])
        if path.endswith("/plan"):
            return httpx.Response(200, json=self.plan())
        if request.method == "PATCH":
            if self.emitter_status != 200:
                return httpx.Response(self.emitter_status, json={})
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1], **json.loads(request.content)})
        return httpx.Response(404, json={})

    def calls(self, method: str, suffix: str = ""):
        return [r for r in self.requests if r.method == method and r.url.path.endswith(suffix)]


@pytest.fixture
def upstream():
    return Upstream()


@pytest.fixture(params=["sqlite", "postgres"])
def database_url(request, tmp_path):
    """SQLite always; PostgreSQL when TEST_POSTGRES_URL is set (each test gets its own schema)."""
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'agent.db'}"
        return
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("needs TEST_POSTGRES_URL")
    schema = f"t_{uuid.uuid4().hex}"
    admin = create_engine(make_url(url).set(drivername="postgresql+psycopg"))
    with admin.begin() as connection:
        connection.execute(sql(f'CREATE SCHEMA "{schema}"'))
    yield f"{url}?options=-csearch_path%3D{schema}"
    with admin.begin() as connection:
        connection.execute(sql(f'DROP SCHEMA "{schema}" CASCADE'))
    admin.dispose()


@pytest.fixture
def make_client(upstream, database_url):
    """make_client(model) -> TestClient with the lifespan running; closed after the test."""
    clients = []

    def build(model, url=None, **settings):
        app = create_app(Settings(_env_file=None, registry_url="http://registry",
                                  planner_url="http://planner",
                                  agent_database_url=url or database_url, **settings),
                         model=model, transport=httpx.MockTransport(upstream))
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield build
    for client in reversed(clients):
        client.__exit__(None, None, None)
