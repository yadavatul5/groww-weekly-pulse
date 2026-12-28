# Groww Weekly Pulse

Turns public Groww Play Store reviews into a one-page weekly note with the top 3 themes, 3 verbatim quotes, and 3 action ideas. The note is appended to a Google Doc and emailed through the [email-docs-mcp](https://github.com/yadavatul5/email-docs-mcp) server.

GitHub Actions runs it every **Monday at 09:00 IST** for the week that just ended.

**Live dashboard:** [groww-weekly-pulse-q95e.onrender.com](https://groww-weekly-pulse-q95e.onrender.com)

## Setup

Requires [uv](https://docs.astral.sh/uv/) and, for the shared state, the [GitHub CLI](https://cli.github.com/).

```sh
uv sync
cp .env.example .env   # fill in GROQ_API_KEY and MCP_AUTH_TOKEN
uv run pulse state pull
uv run pulse doctor
```

## Configuration

| File | Contents |
|---|---|
| `config/pulse.yaml` | Sources, analysis window, theme scoring, LLM, and delivery targets |
| `config/themes.yaml` | Theme taxonomy, keywords, and examples |
| `config/mcp.yaml` | MCP server URL and tool mapping |
| `.env` | Local secrets (git-ignored) |

### MCP server

Delivery uses [email-docs-mcp](https://github.com/yadavatul5/email-docs-mcp), which holds the Google credentials. `delivery.email_to` and `delivery.document` must be allowed by the server's `ALLOWED_RECIPIENTS` and `ALLOWED_DOC_IDS`. `MCP_AUTH_TOKEN` is the server's bearer token.

## Scheduling

The workflow is `.github/workflows/weekly-pulse.yml`.

- **Schedule:** Monday 09:00 IST (`30 3 * * 1` UTC).
- **Secrets:** `GROQ_API_KEY` and `MCP_AUTH_TOKEN` under the repository's Actions secrets.
- **State:** The database, outputs, and logs are kept in the `pulse-state` release. The hosted read-only app reads it anonymously.

Trigger a run by hand:

```sh
gh workflow run weekly-pulse.yml -f dry_run=true
gh workflow run weekly-pulse.yml -f run_id=2026-W53
```

To pause the schedule, run `gh workflow disable weekly-pulse.yml`.

### Working locally

```sh
uv run pulse state status   # is local data current?
uv run pulse state pull     # load the latest shared state
uv run pulse state push     # upload local changes
```

Local delivery only works when local data is based on the latest shared state, and it saves the result back to GitHub. Config changes apply to scheduled runs after they are pushed to `main`.

## Commands

| Command | Purpose |
|---|---|
| `pulse run [--run ID] [--dry-run]` | Run the whole pipeline for the last completed week |
| `pulse ingest` | Fetch and store reviews |
| `pulse analyze --run ID` | Classify and rank themes |
| `pulse compose --run ID` | Build and validate the note |
| `pulse preview --run ID` | Show the note and its checks |
| `pulse deliver --run ID [--dry-run]` | Append to the Doc and send the email |
| `pulse doctor` | Check config, database, LLM key, and MCP server |
| `pulse prune` | Delete data older than 16 weeks |
| `pulse state pull\|push\|status` | Sync with the shared GitHub state |
| `pulse serve` | Start the web app (read-only hosted mode with `PULSE_READONLY=1`) |
| `pulse eval --phase N` | Run a phase's evaluation gates |

Run commands with `uv run`.

## Web app

```sh
(cd frontend && npm install && npm run build)
uv run pulse serve
```

Open http://127.0.0.1:8000. The local app can also run the pipeline, deliver, import reviews, and change settings. See [frontend/README.md](frontend/README.md).

### Hosted app

A read-only version runs on Render's free tier at [groww-weekly-pulse-q95e.onrender.com](https://groww-weekly-pulse-q95e.onrender.com). It loads the latest `pulse-state` snapshot from GitHub and checks for a newer one at most every 10 minutes while in use. The service sleeps after 15 minutes without traffic, so the first visit can take about a minute.

`Dockerfile` builds the app and `render.yaml` defines the Render service. Pushes to `main` deploy automatically after CI passes. See [docs/deployment-plan.md](docs/deployment-plan.md).

## Troubleshooting

| Problem | Fix |
|---|---|
| A scheduled run failed | Open the workflow run and download the `pulse-logs` artifact, which includes `failure.md`. Re-run the workflow to resume from the failed stage. |
| Delivery outcome is unknown | Check the Doc or Gmail Sent folder, then run `gh workflow run weekly-pulse.yml -f run_id=ID -f resolve=done` or `resolve=retry`. |
| Local data is behind the shared state | Run `uv run pulse state pull`. |
| Another pulse run holds the shared state | Wait for the other run. A lock left by a crashed run expires after two hours. |
| `HTTP 401` from the MCP server | Check that `MCP_AUTH_TOKEN` matches the server's token. |
| No shared state snapshot exists | Create it once from a local database with `uv run pulse state push --init`. |

## Development

```sh
uv run ruff check .
uv run pytest
```

CI runs these checks, builds the frontend, and builds the Docker image.

More detail is in [docs/architecture.md](docs/architecture.md), [docs/implementation-plan.md](docs/implementation-plan.md), [docs/eval.md](docs/eval.md), and [docs/deployment-plan.md](docs/deployment-plan.md).
