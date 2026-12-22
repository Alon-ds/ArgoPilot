"""The field assistant as a LangGraph graph.

The model is free only inside the agent <-> tools loop. What runs first, what needs the
grower's yes, and what goes to a human agronomist is decided by edges written here.
"""

import operator
from typing import Annotated, TypedDict
from uuid import uuid4

import httpx
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from model import Model
from store import Store
from tools import RISKY, TOOLS, Tools

SYSTEM_PROMPT = """You are the AgroPilot field assistant. Growers read you on a phone, in the field.
- How much to water comes only from get_plan. Never estimate or change it yourself.
- Call change_emitter only when the grower says the hardware in the field changed.
- When the grower wants a plot to get more or less water from now on (not just today),
  save it with adjust_plan. get_plan already includes saved adjustments.
- Reply in the language the grower writes in.
- At most 5 short lines.

The farm's plots:
{plots}"""

TRIAGE_PROMPT = """Classify the grower's message.
- agronomist: the grower describes the plants (colour, wilting, spots, pests),
  or equipment failed (burst line, pump down, clogged emitters),
  or wants to water far from the plan (double, or skip more than one day).
- agent: anything else.
urgent: plants are wilting, or a block has had no water for more than a day."""

CLASSIFY = {"toolSpec": {
    "name": "classify",
    "description": "Classify the grower's message.",
    "inputSchema": {"json": {
        "type": "object",
        "properties": {
            "route": {"type": "string", "enum": ["agent", "agronomist"]},
            "urgency": {"type": "string", "enum": ["urgent", "normal"]},
            "reason": {"type": "string"},
        },
        "required": ["route", "urgency", "reason"],
    }},
}}


class FarmNotFound(Exception):
    pass


class UpstreamUnavailable(Exception):
    def __init__(self, service: str):
        super().__init__(service)
        self.service = service


class State(TypedDict, total=False):
    messages: Annotated[list, operator.add]  # the conversation; new messages are appended
    farm_id: str                              # from the X-Farm-Id header, never from the model
    thread_id: str                            # the public conversation id
    plots: list                               # the farm's plots, from load_farm
    approved: bool                            # did the grower confirm? from approval
    route: str                                # "agent" or "agronomist", from triage
    urgency: str                              # "urgent" or "normal", from triage
    reason: str                               # why, from triage


def tool_calls(message: dict) -> list[dict]:
    return [block["toolUse"] for block in message["content"] if "toolUse" in block]


def after_triage(state: State) -> str:
    return "escalate" if state["route"] == "agronomist" else "agent"


def after_agent(state: State) -> str:
    calls = tool_calls(state["messages"][-1])
    if not calls:
        return END
    if any(call["name"] in RISKY for call in calls):
        return "approval"
    return "tools"


def build_graph(*, model: Model, tools: Tools, client: httpx.Client, registry_url: str,
                store: Store, checkpointer):
    registry = registry_url.rstrip("/")

    def load_farm(state: State):
        farm_id = state["farm_id"]
        try:
            farm = client.get(f"{registry}/v1/farms/{farm_id}")
            if farm.status_code == 404:
                raise FarmNotFound(farm_id)
            farm.raise_for_status()
            plots = client.get(f"{registry}/v1/plots", params={"farm_id": farm_id})
            plots.raise_for_status()
            # Never trust the filter alone: keep only this farm's plots.
            return {"plots": [p for p in plots.json() if p["farm_id"] == farm_id]}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise UpstreamUnavailable("registry-service") from error

    def triage(state: State):
        message = model.converse(
            TRIAGE_PROMPT, [state["messages"][-1]], [CLASSIFY], {"tool": {"name": "classify"}})
        try:
            result = tool_calls(message)[0]["input"]
            if result["route"] not in ("agent", "agronomist") or result["urgency"] not in ("urgent", "normal"):
                raise ValueError(result)
            return {"route": result["route"], "urgency": result["urgency"],
                    "reason": str(result["reason"])}
        except (IndexError, KeyError, ValueError, TypeError):
            # An unreadable classification goes to a human, never to the free-running agent.
            return {"route": "agronomist", "urgency": "normal", "reason": "The message could not be classified."}

    def escalate(state: State):
        store.add_escalation(str(uuid4()), state["farm_id"], state["thread_id"],
                             state["urgency"], state["reason"])
        when = "within 2 hours" if state["urgency"] == "urgent" else "on the next working day"
        reply = f"I've passed this to our agronomist. They will call you {when}."
        # Plain code, not the model, answers a grower whose plants may be dying.
        return {"messages": [{"role": "assistant", "content": [{"text": reply}]}]}

    def agent(state: State):
        system = SYSTEM_PROMPT.format(plots=state["plots"])
        return {"messages": [model.converse(system, state["messages"], TOOLS)]}

    def approval(state: State):
        risky = [{"tool": call["name"], "arguments": call["input"]}
                 for call in tool_calls(state["messages"][-1]) if call["name"] in RISKY]
        answer = interrupt(risky)  # pause until the grower answers
        return {"approved": answer == "yes"}

    def run_tools(state: State):
        allowed = {plot["id"] for plot in state["plots"]}
        results = []
        for call in tool_calls(state["messages"][-1]):
            arguments = call["input"]
            if arguments.get("plot_id") not in allowed:
                output = {"error": "This plot is not on the grower's farm."}
            elif call["name"] in RISKY and not state.get("approved"):
                output = {"error": "The grower did not confirm. Do not try again."}
            else:
                output = tools.run(call["name"], state["farm_id"], arguments)
            results.append({"toolResult": {"toolUseId": call["toolUseId"], "content": [{"json": output}]}})
        return {"messages": [{"role": "user", "content": results}]}

    builder = StateGraph(State)
    builder.add_node("load_farm", load_farm)
    builder.add_node("triage", triage)
    builder.add_node("escalate", escalate)
    builder.add_node("agent", agent)
    builder.add_node("approval", approval)
    builder.add_node("tools", run_tools)

    builder.add_edge(START, "load_farm")
    builder.add_edge("load_farm", "triage")
    builder.add_conditional_edges("triage", after_triage, ["escalate", "agent"])
    builder.add_edge("escalate", END)
    builder.add_conditional_edges("agent", after_agent, ["approval", "tools", END])
    builder.add_edge("approval", "tools")
    builder.add_edge("tools", "agent")
    return builder.compile(checkpointer=checkpointer)
