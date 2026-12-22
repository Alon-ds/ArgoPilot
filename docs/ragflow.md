# RAGFlow for AgroPilot (course topic 19)

A knowledge base the field assistant can later cite: FAO-56 and the project's own irrigation notes.
**Not run yet.** RAGFlow needs a machine this session does not have, so everything below is a runbook to follow, not a
record of something that worked. Mark each step done in the checklist as you go.

## Machine

- 4 cores, **16 GB free RAM**, 50 GB disk, Docker with the compose plugin. The AgroPilot EC2 instance is too small:
  use a separate instance (for example `m5.xlarge`) and stop it when you are not demoing, because it costs money while running.
- Security group: inbound 22 from your IP, and 80 from your IP only. RAGFlow has its own login, but the first
  registration on a fresh instance creates the admin, so do not leave it open to the internet.

## Install

```bash
git clone https://github.com/infiniflow/ragflow.git
cd ragflow
git checkout v1.0.0-rc2        # the version the course uses; use the same one
cd docker
docker compose up -d
docker compose logs -f ragflow-server   # wait for the banner with the listening address
```

Open `http://<instance-ip>` and register. The first user is the admin.

## Connect Bedrock

Settings → Model providers → Bedrock. Region `us-east-1`. Authentication with an **API key** (Bedrock console →
API keys), pasted into this form only, never into the repo, an `.env` file or a chat. Then enable:

| Use | Model id |
|---|---|
| Chat | `amazon.nova-pro-v1:0` |
| Embedding | `amazon.titan-embed-text-v2:0` |

Both models must be enabled for your account in the Bedrock console (Model access) before the form accepts them.

## Knowledge base

1. Create a dataset `agropilot`, embedding model `amazon.titan-embed-text-v2:0`.
2. Upload, in this order, so the first answers are easy to check:
   - `docs/p2-design.md` and `docs/multi-day-irrigation-design.md` (how AgroPilot decides, in this project's words)
   - `.claude/skills/irrigation-calc-reference/` (the formulas and worked examples)
   - FAO Irrigation and Drainage Paper 56 (you download it; I did not add it to the repo)
   - your own `agropilot-notes/` (field notes; never customer data or credentials)
3. Parse, then open each file's chunks and read them. A chunk that cuts a formula from its variables is the most
   common failure: switch that file to a larger chunk size or a manual method before you build anything on it.
4. Create a chat assistant bound to the dataset, with chat model `amazon.nova-pro-v1:0`.

## Prove retrieval before trusting it

Ask these and note which chunk the answer cites. Each should come from the file in brackets; an answer with no citation, or
from the wrong file, is a failure to fix before wiring anything else.

| Question | Should cite |
|---|---|
| How does AgroPilot turn ET0 into litres per plot? | irrigation-calc-reference |
| What does the soil bucket represent? | irrigation-calc-reference |
| What happens when a cycle does not finish inside the forecast days? | multi-day-irrigation-design |
| What is Kc and how does it change over the season? | FAO-56 |
| Which questions does the assistant send to an agronomist? | agent-service README (add it) |

And one that must **not** be answered from the corpus ("What is the price of tomatoes today?"): the assistant should say
it does not know. If it invents a number, tighten the system prompt before going on.

## Next step, only after the table above passes

RAGFlow exposes an HTTP retrieval API. The natural use is a read-only `search_notes` tool for `agent-service`, added in
`tools.py` next to `get_plan`, with the same rules as the others: arguments validated, errors returned as results, a
fake `httpx.MockTransport` in tests, and the RAGFlow API key as a secret on the host. It is not built: it needs a running
RAGFlow to design against, and retrieval answers must never be treated as an instruction to change a plan.

## Checklist

- [ ] instance up, 16 GB free, port 80 restricted
- [ ] RAGFlow `v1.0.0-rc2` running, admin registered
- [ ] Bedrock models enabled and connected
- [ ] dataset parsed, chunks read
- [ ] the six questions above checked
- [ ] instance stopped or terminated after the demo
