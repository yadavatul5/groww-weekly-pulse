# Groww Weekly Pulse — Deployment Plan (Render)

> Companion to [`architecture.md`](./architecture.md), [`implementation-plan.md`](./implementation-plan.md), and [`eval.md`](./eval.md). This document describes **how to host the web app on Render's free tier**: the target setup, the code changes needed first, configuration, rollout, and operations.

**Status:** Ready to deploy. The changes in §3 and §4 are implemented; the Render service has not been created yet.

---

## 1. Goal and Scope

Host a **read-only** version of the Groww Weekly Pulse web app (`frontend/` and `pulse/web/`) for free on Render. Visitors can read weekly pulses, explore themes, and browse history and pipeline status. The app has no login, so anyone with the URL can open it.

| Responsibility | Where it runs |
|---|---|
| Read-only web app | **Render** free web service |
| Weekly pipeline and delivery (Monday 09:00 IST) | **GitHub Actions**, unchanged |
| Authoritative pipeline state | `pulse-state` release in the private repository `yadavatul5/groww-weekly-pulse` |
| Google Docs and Gmail | `email-docs-mcp` on Render, unchanged |
| Manual runs, imports, and settings changes | Local `pulse serve` or the CLI |

Analysis needs more memory than the free tier provides, so the hosted app never runs the pipeline.

---

## 2. Target Architecture

```mermaid
flowchart LR
    U[Browser] -->|HTTPS| W
    subgraph R["Render free web service"]
        W[Starlette app<br/>read-only API + built React frontend]
        D[(Temporary copy of state)]
        W --- D
    end
    S[(GitHub pulse-state release)] -->|read-only token| W
    A[GitHub Actions<br/>Monday 09:00 IST] <--> S
    A --> G[Groq API]
    A --> M[email-docs-mcp]
```

### Service shape

| Setting | Value | Why |
|---|---|---|
| Service type | Web service | Serves the frontend and the API |
| Runtime | Docker | Builds the frontend and backend together and installs the `gh` CLI |
| Compute plan | `free` (0.1 CPU, 512 MB RAM) | Serving the pages used about 140 MB in a local measurement |
| Storage | None | The app downloads the latest snapshot from GitHub on each start |
| Region | `singapore` | Closest Render region to India. The region cannot be changed later |
| Health check | `/healthz` | New lightweight endpoint (§3.4) |
| Auto-deploy | `checksPass` | Deploys from `main` only after CI passes |

**Cost:** $0.

### Free tier limits

- The service spins down after 15 minutes without traffic and takes about a minute to wake up. Render shows a loading page meanwhile.
- Local files are lost on every restart, redeploy, or spin-down.
- All free web services in the workspace share 750 instance hours a month. Sleeping services use none. If the hours run out, every free web service is suspended until the next month.
- Bandwidth and build minutes are also shared across the workspace.
- Free services have no shell access.

Deleting unused Render projects leaves more of the shared allowance. Keep `email-docs-mcp`, because the weekly delivery depends on it.

---

## 3. Required Changes Before Deploying

### 3.1 Hosted read-only mode

Add a mode enabled by `PULSE_READONLY=1`. Local `pulse serve` stays unchanged.

- Bind to `0.0.0.0` on the port in `PORT` (Render's default is 10000) and run one worker.
- Accept only `RENDER_EXTERNAL_HOSTNAME` and any custom domain in `PULSE_ALLOWED_HOSTS` as the `Host` header.
- Register only the read endpoints:

| Endpoint | Purpose |
|---|---|
| `GET /api/runs` | Run list, current week, and schedule |
| `GET /api/runs/{run_id}` | Note, stats, validation, delivery status |
| `GET /api/runs/{run_id}/themes` | Ranked themes and "Other" |
| `GET /api/runs/{run_id}/themes/{theme_id}` | Theme detail and sample reviews |
| `GET /api/runs/{run_id}/trends` | Weekly share of the top 3 themes |
| `GET /api/runs/{run_id}/pipeline` | Stage status |
| `GET /api/settings` | Sources, window, schedule, and retention |

Every other `/api` path returns `404`, including jobs, delivery, resolution, dry run, health checks, import, state sync, and settings updates. Leaving these routes unregistered also keeps the delivery and ingestion code from being loaded.

### 3.2 Loading state from GitHub

- Read the repository from `PULSE_GITHUB_REPO`. `github_repo()` currently needs a `.git` directory, which the container does not have.
- Install the `gh` CLI in the image and authenticate it with `GH_TOKEN`.
- Include `.github/workflows/weekly-pulse.yml` in the image, because the scheduler status looks for it.
- Refuse to start if `PULSE_GITHUB_REPO` or `GH_TOKEN` is missing.
- On startup, pull the latest snapshot with `state.pull(root, store, backup=False)` before serving.
- While the app is in use, check for a newer snapshot at most once every 10 minutes. Do this in the background when a request arrives, and swap the files in while reads wait briefly.
- If a refresh fails, keep serving the current copy and log the error.
- Never write to GitHub from the hosted app.

### 3.3 Public data

- Return `null` for `recipient` and `doc_url` in hosted mode, so the email address and Doc link stay private.
- Keep the existing protections in `views.py`: no review keys, message IDs, secrets, or PII-flagged reviews.
- Add `X-Robots-Tag: noindex`, `Strict-Transport-Security`, `Referrer-Policy: no-referrer`, and a `Content-Security-Policy` limited to the app's own origin.

### 3.4 Health check

Add `/healthz`, which returns `200` once the snapshot is loaded and the database opens. It must not call GitHub, because Render fails a check that takes more than five seconds.

### 3.5 Frontend

- Include `read_only: true` in the `/api/runs` response so the frontend knows which mode it is in.
- Hide **Deliver pulse**, the pipeline run, resume, and dry-run buttons, pending-step resolution, the health check panel, file import, **Sync from GitHub**, and the window editor.
- Hide the recipient and Doc rows when they are `null`.
- Stop polling `/api/jobs`.
- Replace local-only wording, such as "Check that `pulse serve` is running" and "Start a run from the Pipeline page."

### 3.6 Performance on 0.1 CPU

- Cache API responses per snapshot, since the data only changes when a new snapshot arrives.
- Let browsers cache the hashed files in `/assets/`.
- Limit the thread pool so concurrent requests do not exhaust memory.

---

## 4. Packaging

### `Dockerfile`

The viewer does not need PyTorch, `sentence-transformers`, the MCP SDK, or the Play Store scraper. Leaving them out keeps the image small and the build fast.

See [`Dockerfile`](../Dockerfile). It builds the frontend, installs the pruned Python dependencies, and adds a pinned, checksum-verified GitHub CLI release. The image defaults to `PULSE_READONLY=1`.

The snapshot is unpacked into `/app/data`, `/app/out`, and `/app/logs` at runtime. Read-only mode refuses to start inside a git checkout, so it cannot overwrite local data.

### `.dockerignore`

Exclude `.env`, `.env.*`, `.git`, `.venv`, `data`, `out`, `logs`, `evals`, `tests`, `docs`, `stitch_groww_weekly_pulse_app`, `frontend/node_modules`, and `frontend/dist`.

### `render.yaml`

```yaml
services:
  - type: web
    name: groww-weekly-pulse
    runtime: docker
    plan: free
    region: singapore
    branch: main
    autoDeployTrigger: checksPass
    healthCheckPath: /healthz
    buildFilter:
      ignoredPaths:
        - docs/**
        - evals/**
        - tests/**
        - stitch_groww_weekly_pulse_app/**
        - README.md
    envVars:
      - key: PULSE_READONLY
        value: "1"
      - key: PULSE_GITHUB_REPO
        value: yadavatul5/groww-weekly-pulse
      - key: GH_TOKEN
        sync: false
```

---

## 5. Environment Variables

| Variable | Purpose | Source |
|---|---|---|
| `PULSE_READONLY` | Enables the hosted read-only mode | `render.yaml` |
| `PULSE_GITHUB_REPO` | Repository holding the shared state | `render.yaml` |
| `GH_TOKEN` | Reads the `pulse-state` release | Fine-grained GitHub token limited to `yadavatul5/groww-weekly-pulse`, with **Contents: Read-only** |
| `PULSE_ALLOWED_HOSTS` | Optional custom domains | Set only when a custom domain is added |

Render supplies `PORT` and `RENDER_EXTERNAL_HOSTNAME`. `GROQ_API_KEY` and `MCP_AUTH_TOKEN` stay in GitHub Actions and are not stored on Render.

---

## 6. Rollout

### Step 1: Build and verify locally

1. Implement the changes in §3 and add the tests in §7.
2. Add a CI job that builds the Docker image.
3. Run the image locally with `PULSE_READONLY=1`, `PULSE_GITHUB_REPO`, `GH_TOKEN`, and `PULSE_ALLOWED_HOSTS=localhost`, limited to 512 MB of memory. Confirm that it loads the latest snapshot and serves every page.

### Step 2: Create the Render service

1. Remove any unused Render projects, keeping `email-docs-mcp`.
2. Push the changes to `main` and wait for CI to pass.
3. In the Render Dashboard, create a new Blueprint from `yadavatul5/groww-weekly-pulse`. Grant Render's GitHub app access to that repository only.
4. Enter `GH_TOKEN` when prompted.
5. Wait for the first deploy to become live.

### Step 3: Smoke test

1. Open the `onrender.com` URL and confirm the latest week matches the shared state.
2. Open Weekly Pulse, Themes, History, Pipeline, and Settings, and reload a deep link such as `/themes`.
3. Confirm no run, deliver, import, or edit controls appear, and that the email address and Doc link are absent.
4. Send `POST /api/jobs` and confirm `404`.
5. Restart the service and confirm it loads the data again.

### Step 4: After the next weekly run

After the next scheduled GitHub Actions run, confirm the new week appears in the app.

---

## 7. Verification

| Check | Expected result |
|---|---|
| Read endpoints in read-only mode | Same data as local mode |
| Every write or pipeline endpoint | `404` |
| Read-only mode without `PULSE_GITHUB_REPO` or `GH_TOKEN` | Startup fails |
| Unknown `Host` | `403` |
| Newer snapshot on GitHub | Loaded on the next refresh |
| Failed refresh | Current data is still served |
| API responses | No recipient, Doc link, secrets, review keys, or PII-flagged reviews |
| `/healthz` | Responds within five seconds |
| Memory | Below 400 MB |
| Image contents | No `.env`, database, eval datasets, or PyTorch |
| Local `pulse serve` | Unchanged |

---

## 8. Operations

- **Deploys:** Merges to `main` deploy automatically after CI passes. Changes only to docs, tests, or eval data do not redeploy, which saves build minutes.
- **New data:** Weekly runs need no redeploy. The app picks up the new snapshot on its next start or refresh.
- **Rollback:** Use Render's rollback. If a release adds a database migration, keep Render and GitHub Actions on the same schema version.
- **Monitoring:** Check memory on the service's Metrics page and shared usage on the Billing page.
- **Token rotation:** Give `GH_TOKEN` an expiry date and replace it on Render before it expires.
- **Manual work:** Use local `pulse serve` or the CLI for runs, imports, and delivery fixes.

---

## 9. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| First visit takes about a minute | The free service was asleep | Wait; this is expected on the free tier |
| Deploy fails its health check | Startup could not load the snapshot | Read the service logs and check `GH_TOKEN` |
| `403` on every page | Host is not in the allowlist | Add the custom domain to `PULSE_ALLOWED_HOSTS` |
| The latest week is missing | The refresh has not run, or GitHub requests are failing | Wait 10 minutes, then check the logs |
| Service restarts | Out of memory | Check the Metrics page and reduce caching or concurrency |
| Service is suspended | The workspace used up its free hours or bandwidth | Check the Billing page and remove unused services |

---

## 10. Checklist

- [x] Hosted read-only mode and host allowlist
- [x] `PULSE_GITHUB_REPO`, startup pull, and refresh
- [x] Hidden recipient and Doc link, and security headers
- [x] `/healthz`
- [x] Read-only frontend
- [x] Response caching
- [x] `Dockerfile`, `.dockerignore`, and `render.yaml`
- [x] Docker build in CI
- [ ] Render service created and smoke tested
- [ ] Next weekly run visible in the app
