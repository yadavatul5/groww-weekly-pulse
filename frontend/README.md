# Groww Weekly Pulse frontend

React and Vite app for browsing weekly pulses and running the pipeline. The API lives in `pulse/web/`.

## Run

From the repository root:

```sh
(cd frontend && npm install && npm run build)
uv run pulse serve
```

Then open http://127.0.0.1:8000.

## Scheduled runs

The weekly pulse runs on GitHub Actions. This app reads a local copy of the data. Use **Sync from GitHub** in Settings, or `uv run pulse state pull`, to load the latest scheduled runs. Delivering from the app requires that copy to be current and saves the result back to GitHub.

## Develop

Keep `uv run pulse serve` running and start the Vite dev server, which proxies `/api` to it:

```sh
cd frontend && npm run dev
```
