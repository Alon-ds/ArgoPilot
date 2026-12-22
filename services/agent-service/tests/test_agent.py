"""The graph and the HTTP API, with a scripted model and mocked services."""

import sqlite3

import httpx
import psycopg
import pytest
from sqlalchemy.exc import OperationalError

import graph as graph_module
from conftest import EAST, FARM, HEADERS, NORTH, OTHER_FARM, STRANGER, FakeModel, call, classify, text
from model import ModelUnavailable


def chat(client, message="hello", thread_id=None, headers=HEADERS):
    body = {"message": message}
    if thread_id:
        body["thread_id"] = thread_id
    return client.post("/v1/chat", json=body, headers=headers)


def assert_problem(response, status, code):
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert (body["status"], body["code"]) == (status, code)
    return body


# --- reading the plan -------------------------------------------------------

def test_plan_question_calls_the_planner_and_answers(make_client, upstream):
    model = FakeModel(triage=[classify()], agent=[call("get_plan", plot_id=NORTH), text("Water 248 minutes.")])
    response = chat(make_client(model), "How long do I water North block today?")
    assert response.status_code == 200
    body = response.json()
    assert (body["reply"], body["route"], body["pending"]) == ("Water 248 minutes.", "agent", None)
    plan_calls = upstream.calls("GET", "/plan")
    assert [r.url.params["days"] for r in plan_calls] == ["3"]
    assert plan_calls[0].url.path == f"/v1/plots/{NORTH}/plan"
    # The model saw the farm's own plots and nobody else's.
    system = model.requests[1]["system"]
    assert "North block" in system and "East block" in system and "Not yours" not in system
    # The model got the plan back as a tool result.
    result = model.requests[2]["messages"][-1]["content"][0]["toolResult"]["content"][0]["json"]
    assert result["days"][0]["run_minutes"] == 248 and result["adjustment_percent"] == 0


def test_conversation_continues_in_the_same_thread(make_client):
    model = FakeModel(triage=[classify(), classify()], agent=[text("First."), text("Second.")])
    client = make_client(model)
    first = chat(client, "How long today?").json()
    second = chat(client, "And tomorrow?", first["thread_id"]).json()
    assert second["thread_id"] == first["thread_id"] and second["reply"] == "Second."
    texts = [m["content"][0].get("text") for m in model.requests[-1]["messages"]]
    assert texts == ["How long today?", "First.", "And tomorrow?"]
    history = client.get(f"/v1/chat/{first['thread_id']}", headers=HEADERS).json()
    assert [(m["role"], m["text"]) for m in history["messages"]] == [
        ("user", "How long today?"), ("assistant", "First."),
        ("user", "And tomorrow?"), ("assistant", "Second.")]
    assert history["pending"] is None


# --- request validation and isolation ---------------------------------------

def test_requests_without_a_valid_farm_or_message_are_rejected(make_client):
    client = make_client(FakeModel())
    for headers in ({}, {"X-Farm-Id": "not-a-uuid"}):
        assert_problem(chat(client, headers=headers), 422, "VALIDATION")
    assert_problem(client.post("/v1/chat", json={"message": ""}, headers=HEADERS), 422, "VALIDATION")
    assert_problem(client.post("/v1/chat", json={"message": "x" * 2001}, headers=HEADERS), 422, "VALIDATION")
    assert_problem(client.post("/v1/chat", json={}, headers=HEADERS), 422, "VALIDATION")


def test_unknown_threads_and_other_farms_threads_are_404(make_client):
    model = FakeModel(triage=[classify()], agent=[text("Hi.")])
    client = make_client(model)
    thread = chat(client).json()["thread_id"]
    other = {"X-Farm-Id": OTHER_FARM}
    unknown = "99999999-9999-9999-9999-999999999999"
    assert_problem(chat(client, thread_id=unknown), 404, "NOT_FOUND")
    assert_problem(chat(client, thread_id=thread, headers=other), 404, "NOT_FOUND")  # not theirs
    assert_problem(client.get(f"/v1/chat/{thread}", headers=other), 404, "NOT_FOUND")
    assert_problem(client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=other),
                   404, "NOT_FOUND")


def test_unknown_farm_is_404(make_client, upstream):
    upstream.farm_exists = False
    assert_problem(chat(make_client(FakeModel())), 404, "NOT_FOUND")


def test_health_and_unknown_route(make_client):
    client = make_client(FakeModel())
    assert client.get("/health").json() == {"status": "ok"}
    assert_problem(client.get("/missing"), 404, "NOT_FOUND")
    assert_problem(client.put("/v1/chat"), 405, "METHOD_NOT_ALLOWED")


# --- human in the loop ------------------------------------------------------

def emitter_model(*final):
    return FakeModel(triage=[classify()], agent=[
        call("change_emitter", plot_id=EAST, emitter_id="drip-2"), *final])


def test_changing_an_emitter_waits_for_the_growers_yes(make_client, upstream):
    client = make_client(emitter_model(text("Done, East block has the new emitter.")))
    pending = chat(client, "We replaced the emitters on East block.").json()
    assert pending["reply"] is None
    assert pending["pending"] == [{"tool": "change_emitter", "arguments": {"plot_id": EAST, "emitter_id": "drip-2"}}]
    assert upstream.calls("PATCH") == []          # nothing changed before the yes
    thread = pending["thread_id"]
    assert_problem(chat(client, "hello?", thread), 409, "CONFLICT")
    assert client.get(f"/v1/chat/{thread}", headers=HEADERS).json()["pending"] == pending["pending"]

    done = client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS).json()
    assert (done["reply"], done["pending"]) == ("Done, East block has the new emitter.", None)
    patches = upstream.calls("PATCH")
    assert len(patches) == 1 and patches[0].url.path == f"/v1/plots/{EAST}"
    assert httpx.Request("PATCH", "http://x", content=patches[0].content).content == b'{"emitter_id":"drip-2"}'
    assert_problem(client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS),
                   409, "CONFLICT")


def test_a_no_changes_nothing_and_the_model_is_told(make_client, upstream):
    model = emitter_model(text("OK, I left it as it was."))
    client = make_client(model)
    thread = chat(client, "We replaced the emitters.").json()["thread_id"]
    done = client.post(f"/v1/chat/{thread}/confirm", json={"answer": "no"}, headers=HEADERS).json()
    assert done["reply"] == "OK, I left it as it was."
    assert upstream.calls("PATCH") == []
    result = model.requests[-1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["json"]
    assert result == {"error": "The grower did not confirm. Do not try again."}


def test_confirm_needs_a_pending_question_and_a_valid_answer(make_client):
    client = make_client(FakeModel(triage=[classify()], agent=[text("Hi.")]))
    thread = chat(client).json()["thread_id"]
    assert_problem(client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS),
                   409, "CONFLICT")
    assert_problem(client.post(f"/v1/chat/{thread}/confirm", json={"answer": "maybe"}, headers=HEADERS),
                   422, "VALIDATION")
    unknown = "99999999-9999-9999-9999-999999999999"
    assert_problem(client.post(f"/v1/chat/{unknown}/confirm", json={"answer": "yes"}, headers=HEADERS),
                   404, "NOT_FOUND")


def test_a_plot_of_another_farm_is_refused_even_after_a_yes(make_client, upstream):
    model = FakeModel(triage=[classify()], agent=[
        call("change_emitter", plot_id=STRANGER, emitter_id="drip-2"), text("I can't do that.")])
    client = make_client(model)
    thread = chat(client, "Change it.").json()["thread_id"]
    client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS)
    assert upstream.calls("PATCH") == []
    result = model.requests[-1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["json"]
    assert result == {"error": "This plot is not on the grower's farm."}


# --- long-term memory -------------------------------------------------------

def test_an_adjustment_is_saved_and_applied_to_every_later_plan(make_client, upstream):
    model = FakeModel(triage=[classify(), classify()], agent=[
        call("adjust_plan", plot_id=NORTH, percent=15), text("Saved +15%."),
        call("get_plan", plot_id=NORTH), text("Water 285 minutes.")])
    client = make_client(model)
    thread = chat(client, "The sandy corner dries out. Give it 15% more.").json()["thread_id"]
    client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS)
    new_thread = chat(client, "How long today?").json()["thread_id"]  # a different conversation
    assert new_thread != thread
    plan = model.requests[-1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["json"]
    assert plan["adjustment_percent"] == 15
    assert [day["run_minutes"] for day in plan["days"]] == [285, 285, 285]  # 248 * 1.15
    assert [day["litres"] for day in plan["days"]] == [1150, 1150, 1150]


def test_adjustments_over_the_limit_or_invalid_are_refused(make_client):
    model = FakeModel(triage=[classify()] * 3, agent=[
        call("adjust_plan", plot_id=NORTH, percent=50), text("Needs an agronomist."),
        call("adjust_plan", plot_id=NORTH, percent="a lot"), text("Invalid."),
        call("adjust_plan", plot_id=NORTH, percent=True), text("Invalid.")])
    client = make_client(model)
    errors = []
    for _ in range(3):
        thread = chat(client, "Give it a lot more.").json()["thread_id"]
        client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS)
        errors.append(model.requests[-1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["json"])
    assert errors[0] == {"error": "More than 30% needs an agronomist."}
    assert all("error" in e for e in errors[1:])


def test_an_adjustment_can_be_removed_and_survives_a_restart(make_client, upstream, database_url):
    first = FakeModel(triage=[classify()], agent=[call("adjust_plan", plot_id=NORTH, percent=10), text("Saved.")])
    client = make_client(first)
    thread = chat(client, "10% more.").json()["thread_id"]
    client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS)
    client.__exit__(None, None, None)  # the service stops

    second = FakeModel(triage=[classify(), classify()], agent=[
        call("get_plan", plot_id=NORTH), text("Water 273 minutes."),
        call("adjust_plan", plot_id=NORTH, percent=0), text("Removed.")])
    restarted = make_client(second)
    chat(restarted, "How long?")
    plan = second.requests[-1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["json"]
    assert plan["adjustment_percent"] == 10 and plan["days"][0]["run_minutes"] == 273
    again = chat(restarted, "Remove the adjustment.").json()["thread_id"]
    restarted.post(f"/v1/chat/{again}/confirm", json={"answer": "yes"}, headers=HEADERS)
    assert restarted.app.state.store.get_adjustment(FARM, NORTH) == 0


def test_a_pending_confirmation_survives_a_restart(make_client, upstream):
    client = make_client(emitter_model())
    pending = chat(client, "We replaced the emitters.").json()
    client.__exit__(None, None, None)

    restarted = make_client(FakeModel(agent=[text("Done.")]))
    assert restarted.get(f"/v1/chat/{pending['thread_id']}", headers=HEADERS).json()["pending"]
    done = restarted.post(f"/v1/chat/{pending['thread_id']}/confirm", json={"answer": "yes"}, headers=HEADERS)
    assert done.json()["reply"] == "Done."
    assert len(upstream.calls("PATCH")) == 1


# --- triage and escalation --------------------------------------------------

@pytest.mark.parametrize("urgency,when", [("urgent", "within 2 hours"), ("normal", "on the next working day")])
def test_sick_plants_go_to_an_agronomist_not_the_agent(make_client, urgency, when):
    model = FakeModel(triage=[classify("agronomist", urgency, "yellow leaves")])
    client = make_client(model)
    body = chat(client, "The leaves on East block are turning yellow.").json()
    assert body["route"] == "agronomist" and when in body["reply"]
    assert model.agent == [] and len(model.requests) == 1  # the free-running agent never saw it
    cases = client.app.state.store.list_escalations(FARM)
    assert [(c["urgency"], c["reason"], c["thread_id"]) for c in cases] == [
        (urgency, "yellow leaves", body["thread_id"])]
    assert client.app.state.store.list_escalations(OTHER_FARM) == []


@pytest.mark.parametrize("answer", [
    text("no tool call"),
    call("classify", route="nobody", urgency="normal", reason="x"),
    call("classify", route="agent", urgency="whenever", reason="x"),
    call("classify", route="agent"),
])
def test_an_unreadable_classification_goes_to_a_human(make_client, answer):
    client = make_client(FakeModel(triage=[answer]))
    body = chat(client).json()
    assert body["route"] == "agronomist"
    assert client.app.state.store.list_escalations(FARM)[0]["reason"] == "The message could not be classified."


def test_edges_route_by_state():
    assert graph_module.after_triage({"route": "agronomist"}) == "escalate"
    assert graph_module.after_triage({"route": "agent"}) == "agent"
    assert graph_module.after_agent({"messages": [text("hi")]}) == graph_module.END
    assert graph_module.after_agent({"messages": [call("get_plan", plot_id=NORTH)]}) == "tools"
    assert graph_module.after_agent({"messages": [call("adjust_plan", plot_id=NORTH, percent=1)]}) == "approval"


# --- tool failures are results, service failures are 503 --------------------

def tool_result(model):
    return model.requests[-1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["json"]


def test_planner_down_is_an_error_result_the_model_can_explain(make_client, upstream):
    upstream.fail.add("/v1/plots/")
    upstream.fail.discard("/v1/plots")
    model = FakeModel(triage=[classify()], agent=[call("get_plan", plot_id=NORTH), text("Planner is down.")])
    # /v1/plots?farm_id still answers, only the plan path starts with /v1/plots/
    body = chat(make_client(model)).json()
    assert body["reply"] == "Planner is down."
    assert tool_result(model) == {"error": "A service is unavailable or returned invalid data. Try again later."}


def test_invalid_tool_calls_are_error_results(make_client):
    model = FakeModel(triage=[classify()] * 2, agent=[
        call("delete_everything", plot_id=NORTH), text("No."),
        call("get_plan", plot_id=NORTH, extra="x"), text("No.")])
    client = make_client(model)
    chat(client)
    assert tool_result(model) == {"error": "Unknown tool: delete_everything."}
    chat(client)
    assert tool_result(model) == {"error": "The tool arguments are invalid."}


def test_a_tool_call_without_a_plot_is_refused(make_client):
    model = FakeModel(triage=[classify()], agent=[call("get_plan"), text("Which plot?")])
    chat(make_client(model))
    assert tool_result(model) == {"error": "This plot is not on the grower's farm."}


def test_emitter_errors(make_client, upstream):
    model = FakeModel(triage=[classify()] * 2, agent=[
        call("change_emitter", plot_id=EAST, emitter_id="nope"), text("No such emitter."),
        call("change_emitter", plot_id=EAST, emitter_id="drip-2"), text("Failed.")])
    client = make_client(model)
    upstream.emitter_status = 422
    thread = chat(client).json()["thread_id"]
    client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS)
    assert tool_result(model) == {"error": "That emitter does not exist."}
    upstream.emitter_status = 500
    thread = chat(client).json()["thread_id"]
    client.post(f"/v1/chat/{thread}/confirm", json={"answer": "yes"}, headers=HEADERS)
    assert "unavailable" in tool_result(model)["error"]


def test_registry_down_is_a_503_with_retry_after(make_client, upstream):
    upstream.fail.add("/v1/")
    response = chat(make_client(FakeModel()))
    body = assert_problem(response, 503, "UNAVAILABLE")
    assert response.headers["retry-after"] == "5" and "registry-service" in body["detail"]


def test_a_garbled_plot_list_is_a_503(make_client, upstream):
    original = upstream.__call__
    upstream.__class__.__call__ = lambda self, request: (
        httpx.Response(200, json={"not": "a list"}) if request.url.path == "/v1/plots" else original(request))
    try:
        assert_problem(chat(make_client(FakeModel())), 503, "UNAVAILABLE")
    finally:
        upstream.__class__.__call__ = type(upstream).__call__


def test_model_down_is_a_503_and_the_thread_recovers(make_client):
    model = FakeModel(triage=[classify(), classify(), classify()],
                      agent=[text("First."), ModelUnavailable("down"), text("Second."), text("Third.")])
    client = make_client(model)
    thread = chat(client, "one").json()["thread_id"]
    assert_problem(chat(client, "two", thread), 503, "UNAVAILABLE")
    # The next message first finishes the stopped turn, then answers the new one.
    body = chat(client, "three", thread).json()
    assert body["reply"] == "Third."
    history = client.get(f"/v1/chat/{thread}", headers=HEADERS).json()["messages"]
    assert [m["text"] for m in history] == ["one", "First.", "two", "Second.", "three", "Third."]


def test_database_failures_are_503(make_client):
    client = make_client(FakeModel())
    for error in (sqlite3.OperationalError("locked"), psycopg.OperationalError("down"),
                  OperationalError("select", {}, Exception("down"))):
        client.app.state.graph.get_state = lambda *a, error=error, **k: (_ for _ in ()).throw(error)
        assert_problem(chat(client, thread_id="99999999-9999-9999-9999-999999999999"), 503, "UNAVAILABLE")
