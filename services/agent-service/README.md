# agent-service

The AgroPilot **field assistant**: a LangGraph agent that growers chat with. It reads plans, changes an emitter
or adjusts a plot's water only after the grower says yes, and hands anything about plants or broken equipment to a
human agronomist. Port `8003`, bound to `127.0.0.1` in production (the frontend calls it on the server side).

```text
grower message -> load_farm -> triage -> escalate -> reply          (sick plants, equipment, big changes)
                                  |
                                  +-> agent <-> tools               (get_plan, change_emitter, adjust_plan)
                                        |          ^
                                        +-> approval (pause: the grower must answer yes/no)
```

The model is free only inside `agent <-> tools`. Everything around it is code: `load_farm` always runs first,
`escalate` is plain code (no model writes the reply to a grower whose plants are dying), and risky tools pass through
`approval`, an `interrupt` that survives a restart because the conversation lives in a PostgreSQL checkpointer.

## Requirements

| # | Requirement |
|---|---|
| F1 | A grower chats in a thread; later messages see earlier ones. |
| F2 | The farm comes only from the `X-Farm-Id` header. The model never chooses the farm, and a plot of another farm is refused. |
| F3 | `get_plan` returns the planner's next 3 days, with the saved adjustment applied. |
| F4 | `change_emitter` and `adjust_plan` run only after an explicit yes; a no changes nothing. |
| F5 | `adjust_plan` is capped at ±30% (`MAX_ADJUSTMENT_PERCENT`) and is remembered across conversations and restarts. |
| F6 | Plant problems, equipment failures and unreadable classifications go to an agronomist (a stored case), never to the free-running agent. |
| N1 | Conversations, pending confirmations, adjustments and cases survive a restart (SQLite in development, PostgreSQL in production). |
| N2 | Errors are `application/problem+json` with the registry's stable codes (`VALIDATION`, `NOT_FOUND`, `CONFLICT`, `UNAVAILABLE`). |
| N3 | A stopped turn (model or database down) is finished by the next message in that thread. |

## API

| Request | Result |
|---|---|
| `POST /v1/chat` `{message, thread_id?}` + `X-Farm-Id` | `{thread_id, reply, route, pending}`. `pending` lists the actions waiting for a yes, and `reply` is then `null`. |
| `POST /v1/chat/{thread_id}/confirm` `{answer: "yes"\|"no"}` | the same shape, after the graph resumed. `409` when nothing is pending. |
| `GET /v1/chat/{thread_id}` | `{messages, pending}` for a reloaded page. |
| `GET /health` | `{"status": "ok"}` |

A thread belongs to the farm that created it: another farm gets `404`. A new message while a confirmation is pending gets `409`.

## Run

```bash
cd services/agent-service
uv sync
cp .env.example .env          # credentials are never put here: boto3 finds ~/.aws or the instance role
uv run uvicorn main:app --factory --port 8003
```

Bedrock needs `bedrock:InvokeModel` for the model in `BEDROCK_MODEL_ID` (on EC2: on the instance role).

## Tests

```bash
uv run --no-sync python -m pytest -n auto --cov --cov-report=term
```

The graph is tested **without a model and without the services**: a scripted fake model, `httpx.MockTransport` for the
registry and planner, and a real database. They cover the edges, the plot guard, the approval flow, persistence across a
restart and the failure paths, and prove nothing about the quality of the model's answers. Set `TEST_POSTGRES_URL` to run
every database test on PostgreSQL as well (each test gets its own schema); CI does. Coverage must stay at 100% (lines and branches).

## Tracing (Langfuse)

Set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` and every chat turn is traced: one trace per
request (`chat`, `confirm`, `chat-resume`) with the graph nodes, model calls and tool results inside. The conversation is
the Langfuse **session** and the farm is the **user**, so one thread reads as one session. Without both keys tracing is off.
A Langfuse that is down or misconfigured only means untraced requests, never a failed chat. Grower messages are sent to
Langfuse, so point `LANGFUSE_HOST` at an instance you control.
