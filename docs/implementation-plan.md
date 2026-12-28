# Groww Weekly Pulse — Implementation Plan

> Companion to [`problemStatement.md`](./problemStatement.md) (what and why) and [`architecture.md`](./architecture.md) (how). This document is the **build order**: phases, tasks, files, tests, and exit criteria.

**Scope:** Version 1 uses **Play Store reviews only** (`com.nextbillion.groww`). App Store ingestion is version 2 (Phase 6).

**Status (28 Dec 2026):** Phases 0–4 and the web app (5A) are built. Phase 5 is built apart from its evaluation command and the two scheduled deliveries. The read-only web app (5B) is live on Render and awaits the next scheduled run. App Store (6) is still to do.

---

## Phase Overview

| Phase | Name | Goal | Depends on | Rough effort | Status |
|---|---|---|---|---|---|
| 0 | Setup & foundations | Repo skeleton, toolchain, config, database, `pulse doctor` | — | 0.5 day | Built |
| 1 | Ingestion & processing | 8–12 weeks of clean, PII-safe Play Store reviews in SQLite | 0 | 1.5 days | Built |
| 2 | Theme analysis | ≤7 themes, every review classified, top 3 ranked | 1 | 2 days | Built |
| 3 | Pulse composition | Valid one-page note (≤250 words, 3 themes / 3 quotes / 3 actions) rendered locally | 2 | 2 days | Built |
| 4 | MCP delivery | Pulse appended to a Google Doc and emailed via `email-docs-mcp` | 3 | 1.5 days | Built |
| 5 | Hardening & scheduling | Tests, retries, manifest, retention, weekly GitHub Actions schedule | 4 | 1.5 days | In progress |
| 5A | Web app | Browse, run, and deliver pulses from a local web app | 4 | 1.5 days | Built |
| 5B | Deployment | Host a read-only web app on Render's free tier | 5, 5A | 1 day | Live |
| 6 | App Store (version 2) | iOS reviews included in the pulse | 5 | 1 day | Planned |

**Version 1 is done when Phases 0–5 are complete.** Phases 5A and 5B add the web app on top of that pipeline. The critical path is 0 → 1 → 2 → 3 → 4 → 5. Phase 4's MCP server, `email-docs-mcp`, is already deployed.

```mermaid
flowchart LR
    p0[0 Setup] --> p1[1 Ingestion] --> p2[2 Themes] --> p3[3 Composition] --> p4[4 Delivery]
    p4 --> p5[5 Hardening]
    p4 --> p5a[5A Web app]
    p5 --> p5b[5B Deployment]
    p5a --> p5b
    p5 --> p6[6 App Store]
```

---

## Decisions Needed Before Starting

| Decision | Needed by | Default if undecided |
|---|---|---|
| Local embedding model | Phase 2 | Decided: `sentence-transformers/all-MiniLM-L6-v2` (small, runs on CPU, no API cost) |
| LLM provider and model, and an API key in `.env` | Phase 3 | Decided: Groq `openai/gpt-oss-120b`, key in `GROQ_API_KEY` |
| Play Store sourcing: public listing via `google-play-scraper` vs manual export | Phase 1 | Public listing, with `FileImportSource` built as the fallback |
| Google Docs + Gmail MCP server(s) | Phase 4 | Decided: [email-docs-mcp](https://github.com/yadavatul5/email-docs-mcp) on Render |
| Email recipient (self or alias) | Phase 4 | Decided: your own Gmail address (`delivery.email_to`) |
| Doc layout: one doc per week vs one running doc | Phase 4 | Decided: one running doc (`delivery.document`), with each week appended |
| Where the weekly schedule runs | Phase 5 | Decided: GitHub Actions in the repository `yadavatul5/groww-weekly-pulse` |
| Web app stack | Phase 5A | Decided: React, TypeScript, and Vite, served by a Starlette API |
| Where the web app is hosted | Phase 5B | Decided: Render's free tier as a read-only viewer, as described in [`deployment-plan.md`](./deployment-plan.md) |

---

## Phase 0 — Setup & Foundations

**Goal:** A runnable, empty pipeline with config loading, a database, and a health check.

### Tasks
- [x] Install toolchain: `uv` (`brew install uv`), then Python 3.11+ via `uv python install 3.11`. The system Python is 3.9 and is not used.
- [x] `git init`, add `.gitignore` (`.env`, `data/`, `out/`, `logs/`, `.venv/`).
- [x] Create `pyproject.toml` with dependencies: `typer`, `pydantic>=2`, `pydantic-settings`, `pyyaml`, `jinja2`, `httpx`, `tenacity`, `google-play-scraper`, `langdetect`, `scikit-learn`, `sentence-transformers`, `mcp`, plus dev dependencies: `pytest`, `pytest-cov`, `ruff`.
- [x] Create the package skeleton from `architecture.md` §8 (`pulse/ingest`, `process`, `store`, `analysis`, `compose`, `render`, `deliver`, `llm`, `prompts`).
- [x] `pulse/config.py`: pydantic settings that load `config/pulse.yaml`, `config/mcp.yaml`, and `.env`, with validation (e.g. `window.weeks` within 8–12, `max_themes` ≤ 7, `max_words` ≤ 250).
- [x] `config/pulse.yaml` with the version 1 defaults (`sources: [play_store]`), and `.env.example`.
- [x] `pulse/store/schema.sql` and `db.py`: create the `reviews`, `runs`, `themes`, and `review_themes` tables, with simple migrations by version number. Later migrations added theme ranking columns, `embeddings`, `llm_usage`, and the delivery columns (schema version 4).
- [x] `pulse/models.py`: `RawReview`, `Review`, `Theme`, `ReviewTheme`, `PulseNote`, `ThemeLine`, `Quote`, `Action`.
- [x] `pulse/run.py`: `run_id` helper (ISO week, e.g. `2026-W52`, in `Asia/Kolkata`) and window calculation.
- [x] `pulse/cli.py`: Typer app with stub commands `ingest`, `analyze`, `compose`, `deliver`, `run`, `preview`, `doctor`, `prune`, `eval`.
- [x] `pulse doctor` (first version): validate config, check the DB is writable, check the LLM key is present.

### Deliverables
- `uv run pulse --help` lists all commands.
- `uv run pulse doctor` prints a pass/fail checklist.

### Tests
- Config validation rejects `weeks: 4`, `max_themes: 8`, and `max_words: 400`.
- `run_id` and window math for week boundaries and year rollover (e.g. `2026-W53` / `2027-W01`).

### Exit criteria
- `pulse doctor` passes for config and DB.
- `pytest` and `ruff` pass.

---

## Phase 1 — Ingestion & Processing (Play Store)

**Goal:** Store 8–12 weeks of normalized, deduplicated, PII-flagged Play Store reviews in SQLite, with no reviewer identity anywhere.

### Tasks
- [x] `pulse/ingest/base.py`: the `ReviewSource` protocol and a `SourceResult` (reviews, status `ok | partial | failed`, error).
- [x] `pulse/ingest/play_store.py`:
  - Fetch newest-first for `com.nextbillion.groww` with `lang=en`, `country=in`, paginated with a continuation token.
  - Stop when `review_date < window_start` or the max-pages guard is hit. If the guard is hit before reaching `window_start`, mark the source `partial` and report the earliest date covered.
  - Before dropping the reviewer's display name, check whether it appears in the review's own text. If it does, set `pii_flag` on that review. The name is held in memory only for this check.
  - Map to `RawReview`, keeping only `source_review_id`, `rating`, `title`, `text`, `date`, `app_version`. **Drop `userName`, `userImage`, and reply metadata here.**
  - Wrap requests with `tenacity` (exponential backoff and jitter) and add a polite delay between pages.
- [x] `pulse/ingest/file_import.py`: CSV, JSON, and JSONL importer from `data/imports/`, with a column mapping under `ingest.file_import`. This is the compliance fallback and later the iOS path.
- [x] `pulse/process/normalize.py`: NFC, whitespace collapse, zero-width stripping, and emoji removal. Casing and punctuation are preserved.
- [x] `pulse/process/pii.py`: detectors for email, Indian phone, PAN, Aadhaar, UPI ID, URLs, and long digit runs (account, order, or ticket numbers). Returns `pii_flag` and match spans.
- [x] `pulse/process/dedupe.py`: `review_key = sha256(source|source_review_id)`, plus a normalized-text hash for near-duplicates.
- [x] `pulse/process/window.py`: filter to `[run_date − weeks, run_date]`.
- [x] Length filter (`pulse/process/language.py`): discard any review with fewer than 8 words (counted after emoji removal).
- [x] Language filter (`pulse/process/language.py`, `langdetect` plus a Hinglish word list): keep only English reviews. Discard every other language, including Hinglish and other languages written in Latin script.
- [x] `pulse/process/pipeline.py` applies the processing steps, and `pulse/ingest/pipeline.py` runs every configured source.
- [x] Upsert into `reviews`, so re-ingesting is idempotent. Previously stored reviews in the window that no longer pass these filters are removed.
- [x] `pulse ingest` CLI: prints counts (fetched, in window, too short, not English, deduped, PII-flagged) and the source status.

### Deliverables
- `data/pulse.db` populated with Groww Play Store reviews for the window.
- `pulse ingest --since … --until …` works and can be re-run safely.

### Tests
- PII detectors: table of positive and negative cases for every pattern, including look-alikes such as prices ("₹1,00,000") and dates, which must not be flagged.
- Adapter boundary: a fixture with `userName` present results in no username in the DB (grep the DB in the test). A review whose text contains the reviewer's own name is flagged.
- Dedupe: the same review ingested twice gives one row.
- Window: reviews just outside the boundary are excluded.
- `FileImportSource`: column mapping with a sample CSV.
- Filters: reviews under 8 words and non-English reviews (including Hinglish) are discarded, and emoji are removed from stored text.

### Exit criteria
- At least 8 weeks of reviews stored (record the count in the PR or notes).
- `SELECT` over `reviews` shows no usernames, avatars, or device IDs. Schema review confirms that no such columns exist.
- Re-running `pulse ingest` adds no new rows for reviews that are already stored.
- Every stored review is in English, has at least 8 words, and contains no emoji.

---

## Phase 2 — Theme Analysis

**Goal:** Classify every in-window review into a fixed set of candidate themes without an LLM, keep at most 7 themes, and rank them to pick the top 3.

### What the cleaned reviews show
Based on the 1,397 cleaned reviews from 4 Oct to 26 Dec 2026 (English, 8+ words, no emoji):

- **Volume:** About 115 reviews a week. The median review is 19 words, and 151 reviews are longer than 60 words.
- **Split ratings:** 610 are negative (1–2★), 106 are neutral (3★), and 681 are positive (4–5★).
- **Praise is mostly generic:** Positive reviews mainly say the app is easy to use, beginner-friendly, or simply good. About a quarter of all reviews name no specific product area, and most of those are praise.
- **Complaints hide inside praise:** Some 4–5★ reviews still complain, usually about brokerage or charges, or ask for a feature.
- **Reviews mix issues:** Roughly 30% mention more than one area. Customer support often appears alongside the original problem, such as a stuck withdrawal that support never resolved.
- **Main complaint areas** (approximate keyword counts): app performance and reliability (~19% of reviews, 65% negative), trading, orders and charts (~13%, 46% negative), charges and brokerage (~11%, 58% negative), customer support (~8%, 75% negative), and money movement and account access (~6%, 56% negative). Mutual funds and SIP (~5%) and IPO (~2%) are smaller.

### Theme strategy
- **Themes describe product areas with something to act on.** Each theme is a concrete part of Groww, such as charges or order execution. Generic praise and generic complaints are not themes.
- **Classification is local.** Weighted keyword rules and local embedding similarity score each review against a fixed taxonomy. This phase makes no LLM calls.
- **Candidate taxonomy for this corpus** (defined in `config/themes.yaml`; each run keeps the top 7):
  1. App performance & reliability: lag, freezing, crashes, login or server errors, problems after updates.
  2. Trading, orders & charts: order execution, stop-loss and target handling, F&O, MTF, IPO, charts and indicators.
  3. Charges & brokerage: brokerage levels, unclear deductions, DP and other fees.
  4. Customer support: slow or scripted responses, unresolved tickets, no human contact.
  5. Money movement & account access: withdrawals, refunds, adding money, KYC, account activation and closure.
  6. Mutual funds & SIP: SIP handling, redemptions, fund data.
  7. Feature requests & usability: missing features, layout and accessibility requests.
- **Classification is weighted toward complaints.** Reviews are split into clauses, and clauses with a complaint or request carry more weight, so praise does not crowd out issues.
- **One primary theme per review.** When a review mixes praise with a complaint or request, classify by the complaint or request. When it mentions several issues, pick the one the reviewer is mainly describing. Support wins only when support itself is the main complaint. A feature request about a specific area goes to that area.
- **Unspecific reviews go to `other`.** Praise or complaints that name no product area are assigned to `other`.
- **Up to 7 themes are kept.** This leaves room for every candidate, including Feature requests & usability, so reviews stay in the theme they describe and quotes remain relevant.
- **New issues are added by hand.** The distinctive terms in `other` are reviewed so the taxonomy can be extended.

### Tasks
- [x] `config/themes.yaml`: the candidate taxonomy above. Each theme has a stable `theme_id`, `label`, `description`, weighted `keywords` (including phrases and common misspellings), 5–10 `examples`, and a `priority`. The file also has `generic_examples` and a `version`. Load and validate it in `pulse/config.py`.
- [x] `config/pulse.yaml`: set `analysis.max_themes` to 7 and add `analysis.taxonomy`, `analysis.embedding_model`, `analysis.min_theme_share`, `analysis.recency_days`, and the `analysis.scoring` weights.
- [x] `pulse/analysis/keywords.py`: split reviews into clauses, mark complaint and request clauses, and compute a keyword score per theme using whole-word and phrase matching.
- [x] `pulse/analysis/embed.py`: embed clauses and theme examples with the local `sentence-transformers` English model, cached in the `embeddings` table by `review_key` and model name. Compute a semantic score per theme from the nearest example, set to 0 when a generic example is closer.
- [x] `pulse/analysis/themes.py`:
  - Combine keyword and semantic scores as described in `architecture.md` §4.4.1, and apply the clause weighting and `priority` rules.
  - Assign each review its highest-scoring theme, or `other` below `min_confidence`.
  - Rank the candidates, drop those below `min_theme_share` (keeping at least `top_themes`), and keep the top `max_themes`. Move reviews from dropped candidates to their best kept theme if it clears `min_confidence`, otherwise to `other`.
  - Persist to `themes` and `review_themes` through `pulse/store/themes.py`.
- [x] `evals/data/golden_themes.v1.jsonl`: hand-label 250 reviews against the candidate taxonomy, split into 100 for tuning and 150 held out. Tune keywords, examples, and thresholds on the tuning split only.
- [x] `pulse/analysis/rank.py`: `score = 0.5·volume_share + 0.3·neg_share + 0.2·recency`, with weights from config, plus the week-over-week delta from the previous run. `volume_share` is measured against reviews assigned to a theme, excluding `other`. Recency covers the last 14 days, because a single week has only about 115 reviews.
- [x] `pulse analyze --run <id>` CLI: prints a theme table (label, count, share, average rating, negative share, score, rank), the `other` count, dropped candidates, and the most distinctive terms among negative `other` reviews. PII-flagged reviews are excluded from the term list.

### Deliverables
- `themes` and `review_themes` populated for the run.
- A readable theme table in the terminal.
- A versioned `config/themes.yaml` and the `golden_themes` dataset.

### Tests
- Keyword matching: whole words and phrases match, and substrings inside other words do not.
- Primary theme: "Good app, but brokerage is too high" goes to Charges & brokerage, and a stuck withdrawal that mentions support goes to Money movement & account access.
- Generic praise and low-confidence reviews go to `other`.
- Theme cap: with `max_themes: 5`, 7 candidates end with at most 5 persisted, and reviews from dropped candidates are reassigned.
- "Other" is never counted toward the 7 themes or ranked.
- Ranking math on a hand-computed fixture.
- Every in-window review gets exactly one assignment.
- Unit tests use a fake embedder, so they run offline without downloading a model.

### Exit criteria
- At most 7 themes. The top 3 make intuitive sense when you read 10 random reviews from each.
- Two consecutive runs on the same data produce identical assignments and top-3 labels (stability check).
- Classification on the held-out split of `golden_themes` meets the targets in `eval.md`.
- "Other" holds less than 20% of negative (1–2★) reviews. Generic praise makes the overall share higher, so that figure is reported but not used as a limit. If the negative share is higher, revise the keywords, examples, or thresholds.

---

## Phase 3 — Pulse Composition

**Goal:** Produce a validated one-page note locally, with 3 themes, 3 verbatim quotes, 3 actions, and 250 words or fewer.

### Tasks
- [x] `pulse/llm/client.py`: the `LLMClient` interface (`complete_json(prompt, schema) -> model`), with retries, a token count, and a temperature from config. Implement the chosen provider in `pulse/llm/providers/`. Other provider names are accepted in config but not implemented.
- [x] Groq provider (`pulse/llm/providers/groq.py`) with `openai/gpt-oss-120b`, and `pulse/llm/limits.py`, which enforces 30 requests/minute, 1,000 requests/day, 8,000 tokens/minute, and 200,000 tokens/day. Usage is stored in the `llm_usage` table. Per-minute limits wait; daily limits stop the run.
- [x] PII masking for LLM input: before any review text is sent to the LLM, replace detected PII spans with `[redacted]`. The masking applies only to the copy sent; stored text stays verbatim for quote slicing, and flagged reviews are never quoted anyway.
- [x] `pulse/analysis/topics.py` and `topics.yaml`: pick the most common concrete issue in each top theme as its focus topic. Quote candidates, action excerpts, and the `one_liner` are built around it.
- [x] `pulse/analysis/quotes.py`:
  - Candidates: reviews in the top-3 themes with `pii_flag = 0` and 8–60 words, preferring 12–40 words and recent ones.
  - Score by theme confidence, specificity, and how well the rating represents the theme. Prefer reviews that describe a concrete problem or request, including complaints inside 4–5★ reviews. Put focus-topic reviews first, and in mostly negative themes use 1–3★ reviews when at least four cover the focus topic. Take the top 10 per theme.
  - `pulse/prompts/pick_quotes.v2.md`: the LLM returns `{candidate_id, start, end}` only, never text.
  - Slice the quote from the stored text in code. Snap the cut to sentence or word boundaries, and add an ellipsis only at cut points.
  - Re-run the PII scan on the excerpt. If it fails, pick the next candidate.
- [x] `pulse/analysis/actions.py` and `pulse/prompts/actions.v2.md`: theme summaries (label, share, negativity, delta, focus topic, chosen quote, 5–8 excerpts) go in, and exactly 3 actions `{title, detail, theme_id, owner_hint}` come out. Excerpts are drawn mainly from negative and mixed reviews, and each action addresses the recurring problem in its theme.
- [x] `pulse/compose/composer.py`: build the `PulseNote`. Code fills in numbers, labels, and quotes. The LLM writes only `one_liner` and action `detail` (`pulse/prompts/compose.v2.md`). Each `one_liner` names the specific issue users report in that theme. The header states that the count covers English Play Store reviews of 8+ words.
- [x] `pulse/compose/validate.py`: every check in `architecture.md` §4.6:
  1. Exactly 3 themes, quotes, and actions.
  2. Rendered word count ≤ 250.
  3. Each quote is an exact substring of its stored review text and comes from the theme it illustrates.
  4. No PII in the rendered output (regex detectors).
  5. Each action references a top-3 theme.
  6. Run theme count ≤ 7.
  7. Theme order, shares, the header count, and every percentage or count in the prose match the computed stats.
- [x] Retry loop: up to 3 compose attempts in total with specific feedback (e.g. "shorten by 18 words"). Overlong notes get a smaller prose budget and trimmed quotes, and failing quotes are replaced. After that, write `out/<run_id>/failure.md` and mark the run `failed`.
- [x] `pulse/render/renderer.py` and templates `pulse.md.j2`, `email.txt.j2`, `doc.j2`.
- [x] `pulse compose --run <id>` and `pulse preview --run <id>` (prints the note, word count, and validator results).

### Deliverables
- `out/<run_id>/pulse.md`, a validated note that matches the template in `architecture.md` §4.7.
- Email and doc payloads rendered, but not yet sent anywhere.

### Tests
- LLM responses recorded as fixtures, so CI runs offline and deterministically.
- PII masking: a review containing a phone number reaches the (mocked) LLM with the number replaced by `[redacted]`.
- Verbatim guard: a paraphrased quote fails validation, and an offset slice passes.
- Word limit: a 260-word note fails, and the retry feedback names the overage.
- PII guard: a quote containing a phone number or email is rejected and the next candidate is used.
- Number guard: "40%" in the text when the stat is 31% fails.
- Snapshot test of the rendered markdown for a fixture run.

### Exit criteria
- `pulse preview` shows a note that passes every validator on real data.
- Manual review: the quotes read naturally, the actions are concrete, and the note scans in under a minute.

---

## Phase 4 — MCP Delivery (Google Docs + Gmail)

**Goal:** Append the weekly pulse to one running Google Doc and email it to yourself, entirely through the `email-docs-mcp` server.

### MCP server
- **Repo:** [yadavatul5/email-docs-mcp](https://github.com/yadavatul5/email-docs-mcp)
- **Deployment:** [email-docs-mcp.onrender.com](https://email-docs-mcp.onrender.com), with the Streamable HTTP endpoint at `https://email-docs-mcp.onrender.com/mcp`.
- **Auth:** A bearer token stored as `MCP_AUTH_TOKEN` in `.env`. The server holds the Google credentials.
- **Tools:**
  - `append_to_google_doc(document, text, start_on_new_line?, tab_id?)` adds plain text to the end of an existing Doc and returns `document_id` and `url`.
  - `send_email(to, subject, body, ...)` sends an email immediately and returns `message_id`.
- **Errors:** Failures return `{"error": {"code", "message"}}`. `UNKNOWN_OUTCOME` means the action may have happened and must not be retried blindly.

The server has no draft or create-doc tools, so delivery uses one running Doc and sends the email directly.

### Tasks
- [x] **MCP server setup:** `email-docs-mcp` is deployed on Render with Google sign-in completed, and both tools appear in `list_tools()`.
- [x] `config/mcp.yaml`: the server URL and timeouts, plus the operation-to-tool mapping for `append_doc` and `send_email`. `args_map` maps logical arguments to tool inputs and `result_map` maps logical results to tool outputs.
- [x] `config/pulse.yaml`: `delivery.email_to` is a single recipient and `delivery.document` is the running Google Doc. Both must be allowed by the server's `ALLOWED_RECIPIENTS` and `ALLOWED_DOC_IDS`.
- [x] `pulse/deliver/mcp_client.py`: Streamable HTTP sessions with the `mcp` Python SDK (connect, list tools, call tool, disconnect), with timeouts long enough for a Render cold start and error mapping for auth, connection, and tool failures.
- [x] `pulse/deliver/adapters.py`: maps logical operations to concrete tool names and arguments, and checks arguments against the tool's input schema. A send tool can only be mapped to `send_email`, and `cc` and `bcc` cannot be mapped.
- [x] `pulse/deliver/deliver.py` and `pulse/store/delivery.py`:
  - Re-validate the saved note and deliver only runs with status `validated` or `delivered`.
  - Doc: append the note as plain text to `delivery.document`, then store `doc_id` and `doc_url`.
  - Email: send to `delivery.email_to` with subject `Groww Weekly Pulse — <run_id>` and a body with the doc link plus the full note, then store `message_id`.
  - Each step runs at most once per `run_id`. A step already recorded is skipped, so a retry after a partial failure only sends the email.
  - Mark each step in `runs.pending_step` before calling it. If the outcome is unknown, later deliveries stop until `pulse deliver --run <id> --resolve done|retry` settles it.
  - Store a hash of the appended note in `runs.delivered_hash`, and refuse to send the email if the note has changed since.
  - On success, set `runs.status = delivered` and record the delivery in the run manifest.
- [x] Extend `pulse doctor` to check the delivery targets, connect to the MCP server, list its tools, and verify that every mapped tool exists with compatible inputs and outputs.
- [x] `pulse deliver --run <id> [--dry-run]`. Dry run prints the exact tool calls without connecting to the server.
- [x] Agent-mode fallback: `delivery.mode: agent` writes `out/<run_id>/delivery_request.json` so an MCP-capable agent (e.g. Cursor) can make the calls. `--resolve done|doc-only|retry` records what the agent did.
- [x] `pulse eval --phase 4`: runs the delivery gates in `eval.md`.

### Deliverables
- The weekly pulse appended to the running Google Doc.
- An email to yourself containing the doc link and the note.

### Tests
- An in-process fake MCP server exposing `append_to_google_doc` and `send_email`. Assert the call sequence and the arguments.
- Re-running `pulse deliver` for the same `run_id` makes no further calls.
- A failed email leaves the run `validated`, and a retry sends only the email.
- An unknown outcome blocks further calls until it is resolved.
- Config validation rejects a send tool mapped to `append_doc`, extra recipients, and insecure server URLs.
- `pulse doctor` names a missing or incompatible tool.

### Exit criteria
- The Doc shows the appended pulse. The email arrives with a working link to the Doc.
- No Google credentials or tokens exist anywhere in this repo (`git grep` check).

---

## Phase 5 — Hardening & Scheduling

**Goal:** A reliable weekly run that never delivers a partial or invalid pulse.

### Tasks
- [x] `pulse run` (`pulse/pipeline.py`): runs the stages end to end for the last completed ISO week, resuming from the last completed stage for the `run_id`. `--run` picks another week, `--dry-run` skips delivery, and `--resolve` settles an unclear delivery step first.
- [x] Run manifest at `out/<run_id>/manifest.json` (sources, counts, themes, taxonomy version, embedding model, LLM model, prompt versions, tokens, validation, delivery, and the `evals` scorecard), matching `architecture.md` §6.
- [x] Structured JSON logs in `logs/<run_id>.jsonl`. Review text is never logged.
- [x] Failure behavior: any stage failure means no delivery, a written `failure.md`, and a non-zero exit code. Delivery failures leave the run `validated`.
- [x] `pulse prune` (`pulse/retention.py`): delete review text, cached embeddings, `out/` folders, and logs older than 16 weeks.
- [x] Scheduling: `.github/workflows/weekly-pulse.yml` runs `pulse run --shared-state` every **Monday 09:00 IST** (`30 3 * * 1` UTC), with a manual trigger for a chosen week, a dry run, or resolving a delivery step. Logs are uploaded as a workflow artifact.
- [x] Shared state (`pulse/state.py`): snapshots of the database, `out/`, and `logs/` in the `pulse-state` release of the repository, with a lock, delivery checkpoints, and `pulse state pull|push|status`.
- [x] CPU-only PyTorch on Linux and a cached embedding model, to keep Actions runs small.
- [x] CI workflow (`.github/workflows/ci.yml`) for lint, tests, the frontend build, and the Docker image.
- [x] Web app integration: shows the GitHub Actions schedule and can sync the shared state (see Phase 5A).
- [x] `README.md`: setup, config, MCP server setup, scheduling, commands, and troubleshooting.
- [x] Test coverage of at least 80% on `process/`, `compose/validate.py`, `analysis/quotes.py`, and `deliver/`.
- [x] End-to-end test: `pulse run --dry-run` on fixture data produces a validated `pulse.md` and a complete manifest.
- [x] Create the shared state in the `pulse-state` release and confirm the workflow can restore and save it. The manual run on 28 Dec 2026 succeeded and skipped the already delivered `2026-W52`.
- [ ] `pulse eval --phase 5`: the Phase 5 gates in `eval.md`.
- [ ] Complete two weekly GitHub Actions deliveries.

### Deliverables
- An unattended weekly GitHub Actions run, the manifest, the README, and a green test suite.

### Exit criteria
- Two consecutive scheduled (or manually triggered) GitHub Actions weekly runs deliver successfully.
- A forced failure (e.g. invalid LLM key or stopped MCP server) produces `failure.md`, a non-zero exit code, and no doc changes and no email sent.
- The version 1 acceptance checklist below is fully ticked.

---

## Phase 5A — Web App

**Goal:** A local web app for reading pulses, exploring themes, and running and delivering the pipeline without the CLI.

### Tasks
- [x] Design: Stitch mockups and a design system in `stitch_groww_weekly_pulse_app/`.
- [x] `pulse/web/views.py`: read-only views for runs, notes, validation, themes, theme details, trends, pipeline status, and settings. Review keys, message IDs, secrets, and PII-flagged reviews are left out.
- [x] `pulse/web/jobs.py`: one background job at a time that runs ingest, analyze, and compose. Delivery is never part of a job.
- [x] `pulse/web/app.py`: Starlette API (`architecture.md` §4.9) with delivery, resolution, dry run, health checks, settings, file import, and state sync. One lock serializes writes.
- [x] Local-only protection: bind to `127.0.0.1`, reject foreign hosts and origins, and require the `x-pulse-client` header on writes.
- [x] `pulse serve [--port]`, which also serves the built frontend from `frontend/dist`.
- [x] `frontend/`: React, TypeScript, Vite, React Router, and Tailwind CSS, with bundled Inter and Material Symbols.
- [x] Shared state in `frontend/src/state.tsx`: selected week in the URL, run list, and job polling.
- [x] **Weekly Pulse** page: note, summary stats, validation, delivery status, copy note, and delivery.
- [x] **Themes** page: ranked themes, "Other" and its emerging terms, focus issue, weekly volume, and sample reviews.
- [x] **History** page: trend chart for the top 3 themes and the list of past runs.
- [x] **Pipeline** page: stage status, run, resume, dry run, delivery, pending-step resolution, and health checks.
- [x] **Settings** page: sources, file import, analysis window, schedule, Sync from GitHub, delivery targets, and retention.
- [x] **Deliver pulse** modal with a preview of the subject, recipient, Doc, and note.
- [x] Responsive layout, empty, loading, and error states.
- [x] Frontend build in CI and `frontend/README.md`.

### Follow-ups
- [ ] Route web jobs through `pulse/pipeline.py`, so they also write `manifest.json`, run logs, and the `evals` scorecard, and apply the 8-week coverage check.
- [ ] Add automated frontend tests for the main pages.

### Deliverables
- `uv run pulse serve` opens the app at `http://127.0.0.1:8000`.

### Tests
- `tests/test_web.py` covers the empty project, run details without review keys or secrets, themes and trends, PII filtering of samples, delivery and dry run, resolution, job resume, failure and exclusivity, the delivered-week lock, settings, import, health, request filtering, and static files.
- `npm run build` type-checks and builds the frontend.

### Exit criteria
- Every page loads on real data and works at desktop and mobile widths.
- A week can be run, reviewed, and delivered from the app.
- The Phase 5A gates in `eval.md` pass.

---

## Phase 5B — Deployment on Render

**Goal:** Host a read-only version of the web app on Render's free tier, showing the state produced by GitHub Actions.

The full plan is in [`deployment-plan.md`](./deployment-plan.md).

### Tasks
- [x] Read-only mode (`pulse/web/hosted.py`) for `pulse serve` that binds to `0.0.0.0:$PORT` and registers only read endpoints.
- [x] `PULSE_GITHUB_REPO`, an anonymous snapshot pull from the public repository on startup, and a refresh at most every 10 minutes.
- [x] Hide the recipient and Doc link, and add security headers.
- [x] `/healthz` for Render's health check.
- [x] Hide run, deliver, import, and edit controls in the frontend.
- [x] Cache API responses per snapshot.
- [x] `Dockerfile`, `.dockerignore`, and `render.yaml`.
- [x] Build the Docker image in CI.
- [x] Create the Render service and run the smoke test. Live at [groww-weekly-pulse-q95e.onrender.com](https://groww-weekly-pulse-q95e.onrender.com) since 28 Dec 2026.
- [ ] Confirm the next scheduled run (`2026-W53`) appears in the hosted app.

### Tests
- `tests/test_hosted.py` covers read-only endpoints, blocked writes, the host allowlist, refresh and refresh failures, hidden details, caching, `/healthz`, and anonymous downloads.

### Exit criteria
- The hosted app shows the latest scheduled run and accepts no writes.
- The Phase 5B gates in `eval.md` pass.

---

## Phase 6 — App Store (Version 2)

**Goal:** Include iOS reviews for Groww (app ID `1404871703`, `in` storefront).

### Tasks
- [ ] Re-test Apple's public customer-reviews RSS feed. On 27 Dec 2026 it returned no entries for any app.
- [ ] If the feed works: implement `pulse/ingest/app_store.py` (10 pages × 50 reviews, newest first, mapped to `RawReview`, with author fields dropped). Treat an empty feed as `partial`.
- [ ] If the feed doesn't work: add an iOS column mapping for `FileImportSource` and document the manual public export steps.
- [ ] Set `sources: [play_store, app_store]`. Add per-store counts to the manifest, and use "Play Store + App Store" in the pulse header.
- [ ] Optional: a per-store split in theme stats, so iOS-specific issues show up.
- [ ] Update the web app's source labels and the App Store entry in Settings.

### Exit criteria
- The pulse covers both stores, quotes can come from either store, and every Phase 3 validator still passes.

---

## Version 1 Acceptance Checklist

Mirrors `problemStatement.md` §8, scoped to version 1:

- [x] 8–12 weeks of public Play Store reviews ingested
- [x] Reviews grouped into ≤7 themes, with the top 3 surfaced
- [x] One-page note with 3 themes, 3 verbatim quotes, and 3 action ideas
- [x] Note is ≤250 words and scannable
- [ ] No PII in the DB, the logs, the note, the doc, or the email (outputs and logs are checked; the manual PII audit is pending)
- [x] Note published to a Google Doc **via MCP**
- [x] Email to self or an alias, containing the note and a link to it, sent **via MCP**
- [x] No custom Google OAuth or REST client code in the repo
- [x] Re-runs are idempotent: no duplicate doc entries or emails

---

## Working Conventions

- **Branches and PRs:** One PR per phase (or per major task within Phases 2–4). Each PR states its exit criteria and pastes the relevant CLI output.
- **Prompts:** Prompts are versioned files (`*.v1.md`, `*.v2.md`). A prompt change means a version bump, and the manifest records the versions used.
- **Taxonomy:** Any change to `config/themes.yaml` bumps its `version`, which the manifest records.
- **Fixtures:** Only anonymized review text in `tests/fixtures/`, with no usernames, so they are safe to commit.
- **Frontend:** Run `npm run build` in `frontend/` before pushing, and check UI changes in the browser. During development, `npm run dev` proxies `/api` to a running `pulse serve`.
- **Evaluation:** Each phase closes only when its gates in [`eval.md`](./eval.md) pass. The `pulse eval --phase <n>` report is attached to the phase PR.
- **Definition of done for every task:** code, tests, `ruff` clean, and the CLI output checked by hand on real data where applicable.
