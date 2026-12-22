import { createServer } from "node:http";
const farm = { id: "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f1001", name: "Negev farm" };
const plot = { id: "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f2001", farm_id: farm.id, name: "South tomato block", area_m2: 1000, crop_id: "tomato", planting_date: "2026-03-01", soil_id: "loam", row_spacing_m: 1.5, emitter_spacing_m: 0.4, emitter_id: "drip", lat: 31.25, lon: 34.79 };
const crops = [{ id: "tomato", name: "Tomato" }, { id: "bell-pepper", name: "Bell pepper" }];
const soils = [{ id: "loam", name: "Loam", available_water_mm_per_m: 175 }, { id: "sand", name: "Sand", available_water_mm_per_m: 83 }];
const emitters = [{ id: "dripnet-pc-1.0", name: "DripNet PC", flow_lph: 1 }, { id: "dripnet-pc-1.6", name: "DripNet PC", flow_lph: 1.6 }];
const problem = (status, title, detail, code) => ({ type: "about:blank", title, status, detail, code });
let mode = "normal";
const threads = new Map(); // thread id -> { messages, pending }
const emitterAction = [{ tool: "change_emitter", arguments: { plot_id: plot.id, emitter_id: "dripnet-pc-1.6" } }];

function agent(req, url, body, send) {
  if (mode === "agent-down") return send(problem(503, "Service Unavailable", "The language model is unavailable.", "UNAVAILABLE"), 503);
  if (req.headers["x-farm-id"] !== farm.id) return send(problem(404, "Not Found", "Farm not found.", "NOT_FOUND"), 404);
  const route = url.pathname.slice("/agent".length);
  const thread = (id) => threads.get(id);
  const reply = (id, text, extra = {}) => {
    const t = thread(id);
    if (text) t.messages.push({ role: "assistant", text });
    return send({ thread_id: id, reply: text ?? null, route: "agent", pending: t.pending, ...extra });
  };
  if (req.method === "POST" && route === "/v1/chat") {
    const input = JSON.parse(body);
    const id = input.thread_id ?? crypto.randomUUID();
    if (!threads.has(id)) threads.set(id, { messages: [], pending: null });
    thread(id).messages.push({ role: "user", text: input.message });
    if (/emitter/i.test(input.message)) { thread(id).pending = emitterAction; return reply(id, null); }
    if (/yellow/i.test(input.message)) return reply(id, "I've passed this to our agronomist. They will call you within 2 hours.", { route: "agronomist" });
    return reply(id, "Water South tomato block 38 minutes today.");
  }
  const confirm = route.match(/^\/v1\/chat\/([^/]+)\/confirm$/);
  if (req.method === "POST" && confirm && thread(confirm[1])) {
    const yes = JSON.parse(body).answer === "yes";
    thread(confirm[1]).pending = null;
    return reply(confirm[1], yes ? "Done. East block now has the new emitter." : "OK, I left it as it was.");
  }
  const history = route.match(/^\/v1\/chat\/([^/]+)$/);
  if (req.method === "GET" && history && thread(history[1])) {
    return send({ thread_id: history[1], messages: thread(history[1]).messages, pending: thread(history[1]).pending });
  }
  return send(problem(404, "Not Found", "Conversation not found.", "NOT_FOUND"), 404);
}

function handle(req, res, body) {
  const url = new URL(req.url, "http://localhost");
  if (url.pathname === "/mode") { mode = url.searchParams.get("value"); res.end("ok"); return; }
  res.setHeader("Content-Type", "application/json");
  const send = (data, status = 200) => { res.statusCode = status; res.end(JSON.stringify(data)); };
  if (url.pathname.endsWith("/health")) {
    if (mode === "health-down" && url.pathname.startsWith("/weather")) return send({ status: "error" }, 503);
    return send({ status: "ok" });
  }
  if (url.pathname.startsWith("/agent/")) return agent(req, url, body, send);
  if (mode === "registry-down" && url.pathname.startsWith("/registry")) return send({ detail: "Database unavailable" }, 503);
  if (req.method === "POST" && url.pathname.startsWith("/registry/v1/")) {
    if (mode === "reject") return send(problem(422, "Unprocessable Entity", "planting_date: planting_date must not be in the future", "VALIDATION"), 422);
    if (mode === "conflict") return send(problem(409, "Conflict", "A plot with this name already exists in the farm.", "CONFLICT"), 409);
    if (mode === "garbled") return send({ unexpected: true }, 201);
    let parsed;
    try { parsed = JSON.parse(body); } catch { return send(problem(422, "Unprocessable Entity", "Body is not JSON", "VALIDATION"), 422); }
    return send({ id: url.pathname.endsWith("/farms") ? "created-farm" : "created-plot", ...parsed }, 201);
  }
  if (url.pathname === "/registry/v1/crops") return send(crops);
  if (url.pathname === "/registry/v1/soils") return send(soils);
  if (url.pathname === "/registry/v1/emitters") return send(emitters);
  if (url.pathname === "/registry/v1/farms") return send([farm, { id: "empty-farm", name: "New farm" }]);
  if (url.pathname === "/registry/v1/plots") return send([plot]);
  if (req.method === "DELETE" && url.pathname.startsWith("/registry/v1/plots/")) {
    if (mode === "delete-missing") return send(problem(404, "Not Found", "Plot not found", "NOT_FOUND"), 404);
    res.statusCode = 204; res.end(); return;
  }
  if (url.pathname.startsWith("/registry/v1/plots/")) return send(plot);
  if (url.pathname.includes("/plan")) {
    if (mode === "timeout") return;
    if (mode === "error") return send({ code: "UPSTREAM_UNAVAILABLE", detail: "weather-service is unavailable" }, 503);
    if (mode === "unknown") return send({ detail: "Plot not found", code: "NOT_FOUND" }, 404);
    const date = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Jerusalem", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
    const today = Date.parse(`${date}T00:00:00Z`) - (mode === "yesterday" ? 86400000 : 0);
    const progressing = mode === "inprogress";
    const day = (i) => {
      const iso = new Date(today + i * 86400000).toISOString().slice(0, 10);
      // An in-progress cycle: a capped 288 L / 1440 min today with a big
      // remainder, still unfinished on the last forecast day (horizon overflow).
      if (progressing) {
        const active = i === 0 || i === 6;
        return { date: iso, et0_mm: 4.7, kc: 0.15, litres: active ? 288 : 0,
          run_minutes: active ? 1440 : 0, stale: false,
          bucket_before_mm: 28.5, bucket_mm: active ? 31.4 : 31.4, bucket_pct: 54,
          required_litres: 2955.55, required_run_minutes: 14778,
          remaining_litres: active ? 2667.55 : 0, remaining_run_minutes: active ? 13338 : 0,
          irrigation_in_progress: active, irrigation_status: i === 0 ? "SCHEDULED" : active ? "CONTINUING" : "NOT_REQUIRED",
          capacity_warning: active };
      }
      const irrigating = i === 0 && mode !== "dry";
      return { date: iso, et0_mm: 6, kc: 1.15, litres: irrigating ? 6900 : 0,
        run_minutes: irrigating ? 38 : 0, stale: mode === "stale",
        bucket_before_mm: 35, bucket_mm: irrigating ? 70 : 35, bucket_pct: irrigating ? 100 : 50,
        required_litres: irrigating ? 6900 : 0, required_run_minutes: irrigating ? 38 : 0,
        remaining_litres: 0, remaining_run_minutes: 0, irrigation_in_progress: false,
        irrigation_status: irrigating ? "COMPLETED" : "NOT_REQUIRED", capacity_warning: false };
    };
    const days = Array.from({ length: 7 }, (_, i) => day(i));
    if (mode === "invalid") delete days[0].run_minutes;
    return send({ plot_id: mode === "mismatch" ? "different-plot" : plot.id, days: mode === "short" ? days.slice(0, 1) : days });
  }
  send({ detail: "Not found" }, 404);
}

createServer((req, res) => {
  const chunks = [];
  req.on("data", (chunk) => chunks.push(chunk));
  req.on("end", () => handle(req, res, Buffer.concat(chunks).toString()));
}).listen(18080, "127.0.0.1");
