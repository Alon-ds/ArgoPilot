"""What the model may do. The model sees TOOLS (JSON descriptions); our code runs FUNCTIONS.

The farm is never an argument: it comes from the X-Farm-Id header, so the model cannot
choose which farm it works on.
"""

import httpx

from store import Store

RISKY = {"change_emitter", "adjust_plan"}  # need the grower's explicit yes
PLAN_DAYS = 3

TOOLS = [
    {"toolSpec": {
        "name": "get_plan",
        "description": "The irrigation plan of a plot for the next 3 days: run_minutes and litres "
                       "per day, including any saved adjustment.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"plot_id": {"type": "string"}},
            "required": ["plot_id"],
        }},
    }},
    {"toolSpec": {
        "name": "change_emitter",
        "description": "Change the emitter of a plot in the registry. This changes every future plan.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"plot_id": {"type": "string"}, "emitter_id": {"type": "string"}},
            "required": ["plot_id", "emitter_id"],
        }},
    }},
    {"toolSpec": {
        "name": "adjust_plan",
        "description": "Water a plot more or less than the plan, from now on. 0 removes the adjustment.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {
                "plot_id": {"type": "string"},
                "percent": {"type": "number", "description": "15 for 15% more, -10 for 10% less"},
            },
            "required": ["plot_id", "percent"],
        }},
    }},
]


class Tools:
    def __init__(self, client: httpx.Client, registry_url: str, planner_url: str,
                 store: Store, max_adjustment_percent: float):
        self.client = client
        self.registry = registry_url.rstrip("/")
        self.planner = planner_url.rstrip("/")
        self.store = store
        self.max_adjustment = max_adjustment_percent

    def run(self, name: str, farm_id: str, arguments: dict) -> dict:
        """Run one tool. A failure is a result the model can read, never a crash."""
        function = getattr(self, f"tool_{name}", None)
        if function is None:
            return {"error": f"Unknown tool: {name}."}
        try:
            return function(farm_id, **arguments)
        except TypeError:
            return {"error": "The tool arguments are invalid."}
        except (httpx.HTTPError, ValueError):
            return {"error": "A service is unavailable or returned invalid data. Try again later."}

    def tool_get_plan(self, farm_id: str, plot_id: str) -> dict:
        response = self.client.get(f"{self.planner}/v1/plots/{plot_id}/plan", params={"days": PLAN_DAYS})
        response.raise_for_status()
        plan = response.json()
        percent = self.store.get_adjustment(farm_id, plot_id)
        factor = 1 + percent / 100
        for day in plan["days"]:
            day["run_minutes"] = round(day["run_minutes"] * factor)
            day["litres"] = round(day["litres"] * factor)
        plan["adjustment_percent"] = percent
        return plan

    def tool_change_emitter(self, farm_id: str, plot_id: str, emitter_id: str) -> dict:
        response = self.client.patch(f"{self.registry}/v1/plots/{plot_id}", json={"emitter_id": emitter_id})
        if response.status_code == 422:
            return {"error": "That emitter does not exist."}
        response.raise_for_status()
        return {"saved": True, "plot": response.json()}

    def tool_adjust_plan(self, farm_id: str, plot_id: str, percent: float) -> dict:
        if isinstance(percent, bool) or not isinstance(percent, int | float):
            raise ValueError("percent must be a number")
        if abs(percent) > self.max_adjustment:
            return {"error": f"More than {self.max_adjustment:g}% needs an agronomist."}
        self.store.set_adjustment(farm_id, plot_id, float(percent))
        return {"saved": True, "adjustment_percent": float(percent)}
