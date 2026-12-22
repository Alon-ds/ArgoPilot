# Deploy runbook (P3)

One workflow (`.github/workflows/deploy.yml`) deploys the whole stack to one EC2 instance on every push to `main`.
It pipes `deploy/deploy.sh` to the instance over ssh. The script is idempotent, so a new machine and a machine
deployed 20 times take the same path.

```text
EC2 (Elastic IP)
  frontend            :3000   open to the internet (security group)
  planner-service     :8002   127.0.0.1
  weather-service     :8001   127.0.0.1
  registry-service    :8000   127.0.0.1
  postgres            container, named volume agropilot-pgdata, 127.0.0.1:5432
```

## One-time setup

1. Ubuntu instance with an Elastic IP. Security group: inbound 22 (your IP / GitHub runners as you choose) and **3000** only.
2. Attach the `agropilot-registry` instance profile from the S3 tutorial. The pipeline writes `AWS_S3_BUCKET` and
   `AWS_REGION`, never access keys.
3. Repository secrets: `EC2_HOST` (the Elastic IP), `EC2_SSH_KEY` (private key of user `ubuntu`),
   `POSTGRES_PASSWORD`, `AWS_REGION`, and `AWS_S3_BUCKET` (may stay empty until the bucket exists: photo routes
   then return an error and everything else works).
   Optional, for Langfuse tracing of the agent: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`
   (empty = tracing off). Langfuse itself needs its own machine or at least 8 GB free; use Langfuse Cloud if the
   instance is small. Create the keys in the Langfuse project settings.
4. Branch protection on `main` that requires the CI checks, because the deploy runs on the merge itself.

## What one run does

1. Installs git, curl, Docker, Node 22 and `uv` when missing.
2. `git fetch` and `git checkout --detach ${{ github.sha }}`. It never follows `main`.
3. Starts (or reuses) the `postgres:16` container on the named volume and re-applies the password from the secret.
4. Rewrites every `services/*/.env` from scratch (mode 0600; URLs point at `127.0.0.1`).
5. `uv sync --locked`, seeds an empty registry database once, `npm ci && npm run build` once.
6. Installs the systemd units from `deploy/systemd/`, runs `systemctl enable` and `restart` for each service.
7. Polls every `/health` (and `/` for the frontend) for up to 60 s and fails the job, printing the last journal lines,
   if one does not answer. A crash on startup is a red deploy.
8. The workflow then requests `http://<elastic-ip>:3000/` from the runner.

## Roll back

Open **Actions → Deploy**, pick the last green run and press **Re-run all jobs**. The run uses its own `github.sha`,
so every service goes back to that commit while `main` on GitHub stays where it is.

## Demo checklist

- [ ] Merge a change that breaks a service: the deploy goes red on `/health`.
- [ ] Re-run the last green deploy: `git -C ~/ArgoPilot rev-parse HEAD` on the instance shows that commit and all `/health` pass.
- [ ] Open `http://<elastic-ip>:3000` and read today's plan for North block.

## Known limits

- Without an Elastic IP the public address changes when the instance stops and starts: update `EC2_HOST` then.
- The deploy disables the hand-made `registry.service` and `argopilot.service` units, which held port 8000.

- The database schema comes from `seed.py` (no migrations yet): a later schema change needs a migration step.
- The ssh host key is learned with `ssh-keyscan` on each run. Pin it in a secret if that matters to you.
- Not run end to end here: the build sandbox has no EC2 or Docker, so the script was syntax-checked and its `.env`
  and password-encoding parts exercised in isolation. The first real run is the real test.
