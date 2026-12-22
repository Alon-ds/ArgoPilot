"""Agent API. Launch with: uvicorn main:app --factory --port 8003"""

import sqlite3
from contextlib import asynccontextmanager, contextmanager
from typing import Annotated
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, FastAPI, Header, HTTPException, Request
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from sqlalchemy.engine import make_url

from config import Settings
from tracing import Tracer
from errors import register_error_handlers
from graph import build_graph
from model import BedrockModel, Model
from schemas import ChatRequest, ChatResponse, ConfirmRequest, History
from store import Store, make_engine
from tools import Tools

FarmId = Annotated[UUID, Header(alias="X-Farm-Id", description="The grower's farm, set by the frontend.")]


@contextmanager
def checkpointer_for(url: str):
    """Conversations survive restarts: SQLite for development, PostgreSQL in production."""
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        connection = sqlite3.connect(parsed.database, check_same_thread=False)
        try:
            saver = SqliteSaver(connection)
            saver.setup()
            yield saver
        finally:
            connection.close()
    else:
        plain = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
        with PostgresSaver.from_conn_string(plain) as saver:
            saver.setup()
            yield saver


def thread_config(farm_id: UUID, thread_id: UUID) -> dict:
    # The farm is part of the key, so one farm can never resume another farm's conversation.
    return {"configurable": {"thread_id": f"{farm_id}:{thread_id}"}}


def pending_actions(snapshot) -> list[dict] | None:
    for task in snapshot.tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


def last_text(message: dict) -> str:
    return "".join(block["text"] for block in message["content"] if "text" in block)


def build_response(thread_id: UUID, result: dict) -> ChatResponse:
    interrupts = result.get("__interrupt__")
    if interrupts:
        return ChatResponse(thread_id=thread_id, reply=None, route=result.get("route"),
                            pending=interrupts[0].value)
    return ChatResponse(thread_id=thread_id, reply=last_text(result["messages"][-1]),
                        route=result["route"], pending=None)


def create_app(settings: Settings | None = None, *, model: Model | None = None,
               transport=None) -> FastAPI:
    settings = settings if settings is not None else Settings()
    router = APIRouter(prefix="/v1/chat", tags=["chat"])

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = Store(make_engine(settings.agent_database_url))
        tracer = Tracer(settings)
        with httpx.Client(timeout=settings.upstream_timeout_seconds, transport=transport) as client, \
                checkpointer_for(settings.agent_database_url) as checkpointer:
            tools = Tools(client, str(settings.registry_url), str(settings.planner_url),
                          store, settings.max_adjustment_percent)
            app.state.store = store
            app.state.tracer = tracer
            app.state.graph = build_graph(
                model=model or BedrockModel(settings), tools=tools, client=client,
                registry_url=str(settings.registry_url), store=store, checkpointer=checkpointer)
            yield
        tracer.close()
        store.engine.dispose()

    app = FastAPI(title="AgroPilot agent-service", version="0.1.0", lifespan=lifespan)
    register_error_handlers(app)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.post("", response_model=ChatResponse)
    def chat(request: Request, body: ChatRequest, farm_id: FarmId):
        graph = request.app.state.graph
        thread_id = body.thread_id or uuid4()
        config = thread_config(farm_id, thread_id)
        if body.thread_id:
            snapshot = graph.get_state(config)
            if not snapshot.values:
                raise HTTPException(404, "Conversation not found.")
            if pending_actions(snapshot):
                raise HTTPException(409, "Answer the pending confirmation first.")
            if snapshot.next:
                # An earlier turn stopped half way (model or service down). Finish it first.
                graph.invoke(None, request.app.state.tracer.config(config, farm_id, thread_id, "chat-resume"))
        message = {"role": "user", "content": [{"text": body.message}]}
        result = graph.invoke({"messages": [message], "farm_id": str(farm_id),
                               "thread_id": str(thread_id)},
                              request.app.state.tracer.config(config, farm_id, thread_id, "chat"))
        return build_response(thread_id, result)

    @router.post("/{thread_id}/confirm", response_model=ChatResponse)
    def confirm(request: Request, thread_id: UUID, body: ConfirmRequest, farm_id: FarmId):
        graph = request.app.state.graph
        config = thread_config(farm_id, thread_id)
        snapshot = graph.get_state(config)
        if not snapshot.values:
            raise HTTPException(404, "Conversation not found.")
        if not pending_actions(snapshot):
            raise HTTPException(409, "Nothing is waiting for a confirmation.")
        result = graph.invoke(Command(resume=body.answer),
                              request.app.state.tracer.config(config, farm_id, thread_id, "confirm"))
        return build_response(thread_id, result)

    @router.get("/{thread_id}", response_model=History)
    def history(request: Request, thread_id: UUID, farm_id: FarmId):
        snapshot = request.app.state.graph.get_state(thread_config(farm_id, thread_id))
        if not snapshot.values:
            raise HTTPException(404, "Conversation not found.")
        messages = [{"role": m["role"], "text": last_text(m)} for m in snapshot.values["messages"]
                    if last_text(m)]
        return History(thread_id=thread_id, messages=messages, pending=pending_actions(snapshot))

    app.include_router(router)
    return app


def app() -> FastAPI:  # uvicorn main:app --factory
    return create_app()
