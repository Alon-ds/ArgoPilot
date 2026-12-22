#!/usr/bin/env bash
# Idempotent deploy of the whole AgroPilot stack on one Ubuntu EC2 instance.
#
# Runs ON the instance (the GitHub workflow pipes it over ssh together with the
# variables below). It works on a brand-new machine and on one deployed 20 times.
#
# Required variables:
#   DEPLOY_SHA          commit to run (the workflow's github.sha, never "main")
#   REPO_URL            https clone URL, e.g. https://github.com/owner/repo.git
#   GH_TOKEN            read-only token used for the fetch; never written to disk
#   POSTGRES_PASSWORD   database password (Actions secret)
#   AWS_S3_BUCKET (may be empty), AWS_REGION   registry photo storage and the agent's Bedrock region. No access keys: the
#                       instance uses its IAM role.
# Optional: APP_DIR (default ~/ArgoPilot), PLAN_TIMEZONE (default Asia/Jerusalem)
set -euo pipefail

: "${DEPLOY_SHA:?}" "${REPO_URL:?}" "${GH_TOKEN:?}" "${POSTGRES_PASSWORD:?}"
: "${AWS_REGION:?}"
# The bucket may be empty until one exists: the registry then answers photo routes with an error.
: "${AWS_S3_BUCKET?}"
APP_DIR="${APP_DIR:-$HOME/ArgoPilot}"
PLAN_TIMEZONE="${PLAN_TIMEZONE:-Asia/Jerusalem}"
APP_USER="$(id -un)"
PG_CONTAINER=agropilot-postgres
PG_VOLUME=agropilot-pgdata
PG_IMAGE=postgres:16
SERVICES=(registry weather planner agent frontend)
export PATH="$HOME/.local/bin:$PATH"

log() { printf '\n==> %s\n' "$*"; }

# ---------------------------------------------------------------- packages
log "System packages"
export DEBIAN_FRONTEND=noninteractive
need_apt=()
for tool in git curl; do command -v "$tool" >/dev/null || need_apt+=("$tool"); done
command -v docker >/dev/null || need_apt+=(docker.io)
if ((${#need_apt[@]})); then
  sudo apt-get update -qq
  sudo apt-get install -y -qq ca-certificates "${need_apt[@]}"
fi
sudo systemctl enable --now docker >/dev/null
sudo usermod -aG docker "$APP_USER" || true
docker_cmd() { sudo docker "$@"; }

if ! command -v node >/dev/null || [[ "$(node -p 'process.versions.node.split(".")[0]')" -lt 22 ]]; then
  log "Node 22"
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt-get install -y -qq nodejs
fi

if ! command -v uv >/dev/null; then
  log "uv"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi

# --------------------------------------------------------------- source code
log "Checkout $DEPLOY_SHA"
if [[ ! -d "$APP_DIR/.git" ]]; then
  git clone --no-checkout "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"
git remote set-url origin "$REPO_URL"
auth="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)"
git -c "http.extraheader=$auth" fetch --quiet origin "$DEPLOY_SHA"
git checkout --quiet --force --detach "$DEPLOY_SHA"
git clean -fdq   # drop stray files; keeps ignored .venv / node_modules for speed
[[ "$(git rev-parse HEAD)" == "$DEPLOY_SHA" ]] || { echo "checkout is not $DEPLOY_SHA" >&2; exit 1; }

# ---------------------------------------------------------------- PostgreSQL
log "PostgreSQL"
docker_cmd volume create "$PG_VOLUME" >/dev/null
if ! docker_cmd container inspect "$PG_CONTAINER" >/dev/null 2>&1; then
  docker_cmd run -d --name "$PG_CONTAINER" --restart unless-stopped \
    -e POSTGRES_USER=registry -e POSTGRES_DB=registry -e POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
    -v "$PG_VOLUME":/var/lib/postgresql/data -p 127.0.0.1:5432:5432 "$PG_IMAGE" >/dev/null
else
  docker_cmd start "$PG_CONTAINER" >/dev/null
fi
for _ in $(seq 60); do
  docker_cmd exec "$PG_CONTAINER" pg_isready -U registry -d registry -q && break
  sleep 1
done
docker_cmd exec "$PG_CONTAINER" pg_isready -U registry -d registry -q \
  || { echo "postgres did not become ready" >&2; exit 1; }
# The agent keeps conversations, adjustments and cases in its own database.
if [[ "$(docker_cmd exec "$PG_CONTAINER" psql -U registry -d registry -tAc "select 1 from pg_database where datname='agent'")" != "1" ]]; then
  docker_cmd exec "$PG_CONTAINER" psql -q -U registry -d registry -c "create database agent"
fi
# The password only applies at first init of the volume; keep it in step with the secret.
docker_cmd exec -i "$PG_CONTAINER" psql -q -U registry -d registry -v ON_ERROR_STOP=1 \
  -v pw="$POSTGRES_PASSWORD" <<<"ALTER USER registry PASSWORD :'pw';"

# ------------------------------------------------------------------ .env files
log "Writing .env files"
pg_pw_encoded="$(python3 -c 'import sys, urllib.parse as u; print(u.quote(sys.argv[1], safe=""))' "$POSTGRES_PASSWORD")"
write_env() {  # write_env <service dir> ; content on stdin; rewritten from scratch
  local file="$APP_DIR/services/$1/.env"
  (umask 077 && cat >"$file.tmp") && mv "$file.tmp" "$file"
}
write_env registry-service <<EOT
DATABASE_URL=postgresql+psycopg://registry:${pg_pw_encoded}@127.0.0.1:5432/registry
AWS_S3_BUCKET=${AWS_S3_BUCKET}
AWS_REGION=${AWS_REGION}
EOT
write_env weather-service <<EOT
FORECAST_TIMEZONE=${PLAN_TIMEZONE}
EOT
write_env planner-service <<EOT
REGISTRY_URL=http://127.0.0.1:8000
WEATHER_URL=http://127.0.0.1:8001
PLANNER_TIMEZONE=${PLAN_TIMEZONE}
EOT
write_env agent-service <<EOT
REGISTRY_URL=http://127.0.0.1:8000
PLANNER_URL=http://127.0.0.1:8002
AGENT_DATABASE_URL=postgresql+psycopg://registry:${pg_pw_encoded}@127.0.0.1:5432/agent
AWS_REGION=${AWS_REGION}
BEDROCK_MODEL_ID=${BEDROCK_MODEL_ID:-amazon.nova-pro-v1:0}
LANGFUSE_PUBLIC_KEY=${LANGFUSE_PUBLIC_KEY:-}
LANGFUSE_SECRET_KEY=${LANGFUSE_SECRET_KEY:-}
LANGFUSE_HOST=${LANGFUSE_HOST:-http://127.0.0.1:3100}
EOT
write_env frontend <<EOT
REGISTRY_URL=http://127.0.0.1:8000
WEATHER_URL=http://127.0.0.1:8001
PLANNER_URL=http://127.0.0.1:8002
AGENT_URL=http://127.0.0.1:8003
PLAN_TIMEZONE=${PLAN_TIMEZONE}
EOT

# ---------------------------------------------------------------- dependencies
log "Python dependencies"
for svc in registry-service weather-service planner-service agent-service; do
  (cd "$APP_DIR/services/$svc" && uv sync --locked --no-dev)
done

log "Registry schema"
# seed.py refuses a non-empty database, so seed once, only when the schema is absent.
if [[ "$(docker_cmd exec "$PG_CONTAINER" psql -U registry -d registry -tAc "select to_regclass('public.farms')")" == "" ]]; then
  (cd "$APP_DIR/services/registry-service" && .venv/bin/python -m seed)
fi

log "Frontend build"
(cd "$APP_DIR/services/frontend" && npm ci --no-audit --no-fund && npm run build)

# --------------------------------------------------------------------- systemd
log "systemd units"
for name in "${SERVICES[@]}"; do
  sed -e "s#@APP_USER@#$APP_USER#g" -e "s#@APP_DIR@#$APP_DIR#g" \
    "$APP_DIR/deploy/systemd/agropilot-$name.service" \
    | sudo tee "/etc/systemd/system/agropilot-$name.service" >/dev/null
done
sudo systemctl daemon-reload
for name in "${SERVICES[@]}"; do sudo systemctl enable "agropilot-$name" >/dev/null 2>&1; done
# Older hand-made single-service units would hold port 8000.
for old in registry.service argopilot.service; do
  sudo systemctl disable --now "$old" >/dev/null 2>&1 || true
done

# restart returns before the process is up, so each service is polled below.
declare -A HEALTH=(
  [registry]=http://127.0.0.1:8000/health
  [weather]=http://127.0.0.1:8001/health
  [planner]=http://127.0.0.1:8002/health
  [agent]=http://127.0.0.1:8003/health
  [frontend]=http://127.0.0.1:3000/
)
failed=0
for name in "${SERVICES[@]}"; do
  log "Restart agropilot-$name"
  sudo systemctl restart "agropilot-$name"
  ok=0
  for _ in $(seq 60); do
    if curl -fsS -o /dev/null --max-time 3 "${HEALTH[$name]}"; then ok=1; break; fi
    sleep 1
  done
  if ((ok)); then
    echo "healthy: $name (${HEALTH[$name]})"
  else
    echo "UNHEALTHY: $name did not answer ${HEALTH[$name]} in 60s" >&2
    sudo journalctl -u "agropilot-$name" -n 40 --no-pager >&2 || true
    failed=1
  fi
done
((failed == 0)) || { echo "deploy of $DEPLOY_SHA FAILED" >&2; exit 1; }
log "Deployed $DEPLOY_SHA"
