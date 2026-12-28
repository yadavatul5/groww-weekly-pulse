# Groww Weekly Pulse — Architecture

> Companion to [`problemStatement.md`](./problemStatement.md). This document describes **how** the system is built: components, data flow, data model, guardrails, integrations, the web app, and the delivery plan. Hosting the web app is covered in [`deployment-plan.md`](./deployment-plan.md).

> **Scope: version 1 uses Play Store reviews only.** Apple's public customer-reviews RSS feed currently returns no entries, so App Store ingestion is deferred to version 2. The pipeline keeps a source-agnostic design (adapter interface, `source` column, quote attribution) so that iOS reviews can be added later without schema or pipeline changes.

---

## 1. Goals and Non-Goals

### Goals
- Ingest the last **8–12 weeks** of public Groww reviews from the **Play Store** (version 1). App Store reviews follow in version 2.
- Classify them into **at most 7 themes**, rank the themes, and surface the **top 3**.
- Produce a **one-page pulse of 250 words or fewer** with **3 verbatim quotes** and **3 grounded action ideas**.
- Publish the pulse to **Google Docs** and email it through **Gmail**, both **through an MCP server only**.
- Guarantee **no PII** in any artifact, and **never alter quote wording**.
- Make runs **repeatable and idempotent**: re-running for the same week never duplicates delivered artifacts.
- Provide a **web app** for reading past pulses, exploring themes, and running and delivering the pipeline by hand.

### Non-Goals
- Scraping behind logins, or any automation that violates store ToS.
- Writing a custom Google OAuth or REST client.
- Emailing anyone other than the one configured recipient.
- Real-time dashboards. The web app shows completed weekly runs.
- App Store ingestion in version 1. It is deferred to version 2.

---

## 2. High-Level Architecture

```mermaid
flowchart LR
    subgraph Sources["Public review sources"]
        PS[Play Store<br/>public reviews]
        AS[App Store<br/>public RSS feed<br/><i>version 2</i>]
        CSV[Manual CSV/JSON<br/>export drop]
    end

    subgraph Pipeline["Pulse pipeline (Python)"]
        ING[1. Ingestion<br/>adapters]
        NORM[2. Normalize +<br/>PII scrub]
        STORE[(SQLite<br/>review store)]
        THEME[3. Theme classification<br/>keywords + local embeddings]
        RANK[4. Theme ranking]
        QUOTE[5. Quote selection]
        ACT[6. Action ideas]
        COMP[7. Note composer]
        VAL{8. Guardrail<br/>validator}
        REND[9. Renderer]
    end

    subgraph Delivery["Delivery (MCP-first)"]
        MCPC[MCP client]
        ED[email-docs-mcp<br/>Docs + Gmail]
    end

    LLM[[LLM provider]]
    WEB[Local web app<br/>React + Starlette API]
    HOST[Hosted read-only app<br/>Render]

    PS --> ING
    AS -. version 2 .-> ING
    CSV --> ING
    ING --> NORM --> STORE
    STORE --> THEME --> RANK --> QUOTE --> ACT --> COMP --> VAL
    VAL -- fail: retry with feedback --> COMP
    VAL -- pass --> REND --> MCPC
    MCPC --> ED
    QUOTE -.-> LLM
    ACT -.-> LLM
    COMP -.-> LLM
    WEB <--> STORE
    STORE -. GitHub snapshot .-> HOST
    WEB -. starts stages .-> ING
    WEB -. confirmed delivery .-> MCPC
```

### Layered view

| Layer | Responsibility | Key modules |
|---|---|---|
| **Ingestion** | Fetch or import public reviews into one common schema | `pulse/ingest/*` |
| **Processing** | Normalize text, strip PII, deduplicate, apply the time window | `pulse/process/*` |
| **Storage** | Persist reviews, runs, theme assignments, cached embeddings, and artifact IDs | `pulse/store/*` (SQLite) |
| **Analysis** | Classify reviews into themes, rank themes, select quotes, generate actions | `pulse/analysis/*` |
| **Composition** | Assemble the note and enforce guardrails | `pulse/compose/*` |
| **Rendering** | Produce the Markdown note, Doc payload, and email payload | `pulse/render/*` |
| **Delivery** | Append to the Google Doc and send the email via MCP | `pulse/deliver/*` |
| **Orchestration** | CLI, config, stage orchestration, run manifest, shared state, scheduling | `pulse/cli.py`, `pulse/run.py`, `pulse/pipeline.py`, `pulse/state.py`, `.github/workflows/weekly-pulse.yml` |
| **Web app** | Browse runs and themes, start pipeline jobs, deliver, import reviews | `frontend/`, `pulse/web/*` |
| **Hosting** | Serve a read-only copy of the web app publicly | `pulse/web/hosted.py`, `Dockerfile`, `render.yaml` |

---

## 3. Technology Choices

| Concern | Choice | Rationale |
|---|---|---|
| Language | **Python 3.11+** (the system Python is 3.9, so install 3.11+ via `uv` or Homebrew) | Strongest ecosystem for NLP and data work; official MCP Python SDK |
| Package manager | `uv` | Fast, reproducible lockfile |
| Storage | **SQLite** | Zero-ops, file-based, enough for a few thousand reviews/week |
| LLM access | Provider-agnostic interface (`LLMClient`) with a **Groq** provider (`openai/gpt-oss-120b`) | Used only for quotes, actions, and note prose. Config accepts other provider names, but only Groq is implemented |
| Theme classification | Fixed taxonomy in `config/themes.yaml`, scored with weighted keyword rules and embedding similarity | No LLM tokens, deterministic results, and stable labels across weeks |
| Embeddings | `sentence-transformers` (local English model, e.g. `all-MiniLM-L6-v2`) | Catches paraphrases that keyword rules miss; runs offline after the first model download. Linux installs use the CPU-only PyTorch build |
| Scheduling | **GitHub Actions** (`.github/workflows/weekly-pulse.yml`) | Runs unattended every week without a local machine being on |
| Analysis helpers | `scikit-learn` (TF-IDF, evaluation metrics) | Finds distinctive terms in unclassified reviews and computes eval metrics |
| Validation | `pydantic` v2 models + custom validators | Strict schemas for LLM structured output |
| MCP | Official **`mcp` Python SDK** (client role, Streamable HTTP transport) | Required MCP-first integration |
| Templating | `jinja2` | Markdown/Doc/email templates |
| CLI | `typer` | `pulse run`, `pulse ingest`, `pulse preview`, … |
| Web API | **Starlette** on `uvicorn` | Small async API that also serves the built frontend |
| Frontend | **React 19**, TypeScript, Vite, React Router, Tailwind CSS | Single-page app built to static files |
| Hosting | **Render** free web service built from `Dockerfile` | Free hosting for the read-only viewer |
| Testing | `pytest`, `pytest-cov`, recorded fixtures | Offline, deterministic tests |

---

## 4. Component Design

### 4.1 Ingestion (`pulse/ingest/`)

Each source is an adapter that implements one interface:

```python
class ReviewSource(Protocol):
    name: str                                   # "play_store" | "app_store" | "file_import"
    def fetch(self, since: date, until: date) -> SourceResult: ...  # reviews, status, error, earliest_date
```

| Adapter | Source | Notes |
|---|---|---|
| `PlayStoreSource` | Public Play Store review listing for `com.nextbillion.groww` (`lang=en`, `country=in`) | Uses publicly visible, unauthenticated review data only, through the `google-play-scraper` library. Sorted by newest, paginated until `since` is reached. **Before production use, confirm this complies with Play's ToS; otherwise switch to `FileImportSource`.** |
| `AppStoreSource` (**version 2, deferred**) | Apple's public customer-reviews RSS JSON feed for Groww (app ID `1404871703`, [listing](https://apps.apple.com/in/app/groww-stocks-mutual-fund-ipo/id1404871703)): `https://itunes.apple.com/in/rss/customerreviews/page={1..10}/id=1404871703/sortby=mostrecent/json` | No login. Capped at about 500 most recent reviews per country (`in` storefront). **As of 27 Dec 2026 the feed returns valid JSON with zero entries, for Groww and for other apps such as Facebook (US), so it may be degraded or deprecated.** When built, the adapter must treat an empty feed as a `partial` source rather than "no reviews", and `FileImportSource` is the fallback for iOS reviews. Not built in version 1. |
| `FileImportSource` | CSV, JSON, or JSONL files in `data/imports/`, or uploaded in the web app | **Compliance fallback**: any official or manual public export. `ingest.file_import.columns` maps export columns to fields. |

**Fields captured** (whatever the source provides): `source`, `source_review_id`, `rating`, `title`, `text`, `date`, `app_version`, `language`.
**Fields deliberately dropped at the adapter boundary:** reviewer name, avatar URL, user ID, device info, developer reply author. They are never written to disk.

Resilience:
- Exponential backoff with jitter (4 attempts), plus a max-pages guard (100 pages of 200).
- Polite rate limiting, a configurable delay between pages (1 second).
- Each adapter fails independently. A run proceeds if at least one source succeeds, and the manifest records which sources were partial.

### 4.2 Processing (`pulse/process/`)

`pulse/process/pipeline.py` applies these steps to every `RawReview`:

1. **Window filter**: Keep reviews where `date ∈ [window_end − window_weeks, window_end]`, with `window_weeks` defaulting to 12 (minimum 8).
2. **Normalize**: Unicode NFC, collapse whitespace, strip zero-width characters, remove emoji, and keep the original casing and punctuation (quotes must stay verbatim to the stored text).
3. **Length filter** (`language.py`): Discard reviews with fewer than 8 words, counted after emoji removal. Reviews with no rating or no text are also dropped. The `word_count` of each kept review is stored.
4. **Language filter** (`language.py`): Keep English reviews only (configurable). Discard every other language, including Hinglish and other languages written in Latin script. Detect language with `langdetect` plus a Hinglish word list.
5. **PII scrub** (`pii.py`):
   - Regex detectors: emails, Indian phone numbers (`(\+91[\-\s]?)?[6-9]\d{9}`), PAN (`[A-Z]{5}\d{4}[A-Z]`), Aadhaar (`\d{4}\s?\d{4}\s?\d{4}`), UPI IDs (`[\w.\-]+@[a-z]{2,}`), demat/account/order/ticket numbers (long digit runs of 8 or more), URLs.
   - Each review gets a `pii_flag`. **Flagged reviews still count toward themes, but they are never eligible as quotes.** This avoids editing a quote's wording to redact it.
6. **Deduplicate**: `review_key = sha256(source|source_review_id)`; near-duplicate text (e.g. spam) is detected via normalized-text hash.

Each ingest also re-checks stored reviews in the window and removes any that no longer pass the length or language filter.

### 4.3 Storage (`pulse/store/`): SQLite schema

```sql
CREATE TABLE reviews (
  review_key      TEXT PRIMARY KEY,          -- sha256(source|source_review_id), no raw IDs
  source          TEXT NOT NULL,             -- play_store | app_store | file_import
  rating          INTEGER,                   -- 1..5
  title           TEXT,
  text            TEXT NOT NULL,             -- normalized, verbatim wording
  review_date     DATE NOT NULL,
  app_version     TEXT,
  language        TEXT,
  word_count      INTEGER,
  pii_flag        INTEGER NOT NULL DEFAULT 0,
  low_content     INTEGER NOT NULL DEFAULT 0, -- unused; reviews under 8 words are discarded
  ingested_at     TIMESTAMP NOT NULL
);

CREATE TABLE runs (
  run_id          TEXT PRIMARY KEY,          -- e.g. 2026-W52
  window_start    DATE, window_end DATE,
  status          TEXT,                      -- running | validated | delivered | failed
  manifest_json   TEXT,                      -- counts, sources, taxonomy, model, prompt versions
  doc_id          TEXT, doc_url TEXT,        -- Google Doc appended to via MCP
  message_id      TEXT,                      -- Gmail message id via MCP
  pending_step    TEXT,                      -- delivery step with an unconfirmed outcome
  delivered_hash  TEXT,                      -- hash of the appended note
  created_at      TIMESTAMP, updated_at TIMESTAMP
);

CREATE TABLE themes (
  run_id TEXT, theme_id TEXT, label TEXT, description TEXT,
  review_count INTEGER, avg_rating REAL, neg_share REAL, score REAL, rank INTEGER,
  volume_share REAL, recency REAL, share_delta REAL,  -- share_delta: change since previous run
  PRIMARY KEY (run_id, theme_id)
);

CREATE TABLE review_themes (
  run_id TEXT, review_key TEXT, theme_id TEXT, confidence REAL,
  PRIMARY KEY (run_id, review_key)
);

CREATE TABLE embeddings (
  review_key TEXT REFERENCES reviews (review_key) ON DELETE CASCADE,
  model TEXT, text_hash TEXT, dim INTEGER, vectors BLOB,  -- cached clause embeddings
  PRIMARY KEY (review_key, model)
);

CREATE TABLE llm_usage (
  id INTEGER PRIMARY KEY, provider TEXT, model TEXT,
  created_at REAL, tokens INTEGER            -- rate-limit ledger
);
```

The schema is created by `pulse/store/schema.sql` and upgraded by the numbered migrations in `pulse/store/db.py` (currently version 4).

Retention: `pulse prune` deletes reviews, their embeddings and assignments, `out/` folders, and logs older than 16 weeks, and `llm_usage` rows older than two days. Each scheduled run applies it. `runs` and `themes` rows are kept as delivery history, and the output of a run with a pending delivery step is kept.

The authoritative copy of the database, `out/`, and `logs/` is the shared state stored in the GitHub repository (see Scheduling in §5).

### 4.4 Analysis (`pulse/analysis/`)

#### 4.4.1 Theme classification: keyword rules plus local embeddings

Theme analysis runs entirely locally and makes no LLM calls.

```mermaid
flowchart TD
    T[config/themes.yaml<br/>candidate themes] --> K
    T --> E
    A[Windowed reviews] --> B[Split into clauses]
    B --> K[Keyword score<br/>weighted terms + phrases]
    B --> E[Semantic score<br/>similarity to theme examples]
    K --> C[Combined score per theme]
    E --> C
    C --> D[Pick primary theme<br/>or 'other']
    D --> F[Keep the top 7 themes<br/>by ranking score]
    F --> G[Reassign reviews from dropped themes]
    G --> H[Persist themes + review_themes]
```

- **Why this approach:** Groww's main product areas are known and change slowly. Keyword rules catch clear terms such as "brokerage", "SIP", and "KYC". Local embeddings catch paraphrases such as "money still hasn't reached my bank". Results are deterministic, and no review text leaves the machine during this stage.
- **Corpus:** The cleaned reviews (1,397 from 4 Oct to 26 Dec 2026, about 115 a week) are split between 610 negative (1–2★), 106 neutral (3★), and 681 positive (4–5★). Praise is mostly generic, some 4–5★ reviews still contain a complaint or request, and roughly 30% of reviews mention more than one area.
- **What counts as a theme:** A concrete product area with something to act on. Generic sentiment, such as "Overall satisfaction", is not a theme.
- **Candidate taxonomy** (`config/themes.yaml`), drawn from the cleaned reviews:
  1. *App performance & reliability*: lag, freezing, crashes, login or server errors, problems after updates.
  2. *Trading, orders & charts*: order execution, stop-loss and target handling, F&O, MTF, IPO, charts and indicators.
  3. *Charges & brokerage*: brokerage levels, unclear deductions, DP and other fees.
  4. *Customer support*: slow or scripted responses, unresolved tickets, no human contact.
  5. *Money movement & account access*: withdrawals, refunds, adding money, KYC, account activation and closure.
  6. *Mutual funds & SIP*: SIP handling, redemptions, fund data.
  7. *Feature requests & usability*: missing features, layout and accessibility requests.
- **Theme definition:** Each candidate has a stable `theme_id`, a `label`, a `description`, weighted `keywords` (terms, phrases, and common misspellings), 5–10 `examples` (short sentences describing typical issues), and a `priority` weight. The file also lists `generic_examples` for praise and complaints that name no product area, and carries a `version` that is recorded in the manifest.
- **Clauses:** Each review is split at sentence punctuation and contrast words such as "but", "however", and "although". A clause is marked as a complaint or request when it contains a cue such as "not working", "too high", "please add", or "why", or when it follows a contrast word. For 1–3★ reviews, every clause is treated as a complaint unless it is clearly praise.
- **Scoring:** For each clause `c` and theme `t`:

```
keyword(c, t)  = min(1, sum of weights of t's matched keywords)
semantic(c, t) = cosine similarity to t's nearest example, rescaled to 0..1
                 (0 when a generic example is closer)
clause(c, t)   = min(1, max(keyword, 0.8·semantic) + 0.2·min(keyword, semantic))
```

  The review's score for `t` is its highest clause score, with a small bonus when more clauses mention `t`. When the review has at least one complaint or request clause that names a theme, scores from its other clauses are discounted. Candidates are ordered by an uncapped version of this score, so themes that both reach 1.0 can still be separated. The weights and rescaling range live under `analysis.scoring` in config and are tuned against the tuning split of `golden_themes`.
- **Primary theme:** Each review gets one primary theme, the highest-scoring candidate:
  - When a review mixes praise with a complaint or request, the clause weighting above makes the complaint or request decide.
  - When it mentions several issues, the highest score wins. Ties are broken by the earliest mention, then by taxonomy order.
  - *Customer support* and *Feature requests & usability* have a lower `priority` (0.85 and 0.8), applied when another theme also clears the threshold. Support therefore wins only when support itself is the main complaint, and a request about a specific area goes to that area.
  - The winning score is stored as `confidence`. Assignments below `min_confidence` (0.5 to start) go to "Other".
- **Hard rule:** The output contains at most 7 named themes, enough to keep all seven current candidates, including *Feature requests & usability*. All candidates are ranked with the formula in §4.4.2, and the top `max_themes` are kept. Candidates holding less than 3% of classified reviews are not eligible, unless they are needed to reach `top_themes`. Reviews from dropped candidates move to their best-scoring kept theme if that score clears `min_confidence`, and otherwise to "Other". "Other" is a catch-all bucket. It is never reported as a theme and never counts toward the 7.
- **Stability across weeks:** `theme_id`s and labels are fixed in config, so week-over-week comparisons stay meaningful. The set of kept themes can still change as the data shifts.
- **Emerging issues:** A fixed taxonomy cannot discover new themes. `pulse analyze` therefore lists the most distinctive terms among negative reviews in "Other", and the counts of dropped candidates, so the taxonomy can be extended by hand. PII-flagged reviews and reviews moved out of dropped candidates are excluded from this list. On the current data, the list surfaces spam calls and privacy concerns.
- **Specificity:** Theme labels stay at the product-area level. The week's specific issue is carried by each theme's `one_liner` in the note.

#### 4.4.2 Theme ranking

For each theme `t`:

```
volume_share(t) = reviews_in(t) / reviews assigned to any theme (excluding "Other")
neg_share(t)    = share of reviews in t with rating ≤ 2
recency(t)      = share of reviews in t from the last 14 days
score(t)        = 0.5·volume_share + 0.3·neg_share + 0.2·recency
```

The same formula first selects the (at most) 7 themes kept for the run, and is then recomputed on those themes after reassignment. The top 3 themes by `score` go into the pulse. The weights are configurable. Week-over-week deltas in `volume_share` are stored in `themes.share_delta` and shown as a trend arrow: ▲ or ▼ for a change of at least 0.5 percentage points, otherwise ▶.

#### 4.4.3 Quote selection: verbatim-safe by construction

Before quotes are chosen, `topics.py` finds each top theme's **focus topic**: the concrete issue raised by the most complaints, with related phrases grouped in `topics.yaml` (for example `withdraw` and `withdrawal`). The quote, the action, and the `one_liner` for that theme are all built around it.

1. **Candidates**: Reviews in the top 3 themes where `pii_flag = 0`, there are 8–60 words, and the review is from the window (12–40 words and recent ones preferred).
2. **Scoring**: High theme confidence, specificity (mentions a concrete feature or flow), rating representative of the theme, and preference for the last 14 days. Reviews that describe a concrete problem or request are preferred, including complaints inside 4–5★ reviews. Candidates about the focus topic come first. In a mostly negative theme, 1–3★ reviews are used when at least four cover the focus topic.
3. **LLM pick**: The LLM sees the top ~10 candidates per theme as `{candidate_id, text}`. It returns a `candidate_id` plus `start`/`end` character offsets for an optional **contiguous** excerpt. It never returns free text.
4. **Extraction**: The quote is sliced from the stored text in code (`text[start:end]`), so the LLM cannot introduce new wording. Trimming at sentence boundaries is allowed and an ellipsis is added only at cut points.
5. **Re-check**: The PII scrub runs again on the excerpt. Usernames and metadata are never attached; the attribution is limited to `— Play Store, ★2` style. Imported reviews are attributed to Play Store.

The result is **one quote per top theme**, three in total.

#### 4.4.4 Action ideas

- The LLM receives a theme summary for each top theme: label, definition, volume share, negativity, 5–8 representative excerpts, and the week-over-week delta. Excerpts are drawn mainly from negative and mixed reviews about the focus topic, and the theme's chosen quote is included so the action matches it.
- It must return **exactly 3** actions. Each action has `{title, detail, theme_id, owner_hint (Product|Support|Eng|Growth)}`.
- **Constraints in the prompt:** concrete, testable within a sprint or two, addresses the recurring problem in its theme, and makes no claims that the evidence doesn't support.

### 4.5 Composition (`pulse/compose/`)

The note is a **pydantic model**:

```python
class PulseNote(BaseModel):
    week_label: str                      # "Week of 21–27 Dec 2026"
    period: str                          # "Reviews analysed: 4 Oct – 27 Dec 2026 · n=1,397 · …"
    themes: list[ThemeLine] = Field(min_length=3, max_length=3)
    quotes: list[Quote] = Field(min_length=3, max_length=3)
    actions: list[Action] = Field(min_length=3, max_length=3)

class ThemeLine(BaseModel):
    label: str; share_pct: int; trend: Literal["up","down","flat"] | None; one_liner: str
class Quote(BaseModel):
    text: str; source: Literal["Play Store","App Store"]; rating: int; review_key: str  # key never rendered
class Action(BaseModel):
    title: str; detail: str; theme_label: str
```

The LLM writes only the short prose fields (`one_liner`, action `detail`). Numbers, quotes, and labels are filled in by code. Each `one_liner` names the specific issue users report in that theme and matches that theme's quote and action. The header states that the count covers English Play Store reviews of 8+ words.

### 4.6 Guardrail Validator (`pulse/compose/validate.py`)

Every check must pass before anything is delivered:

| # | Name | Check | Failure handling |
|---|---|---|---|
| 1 | `counts` | Exactly 3 themes, 3 quotes, and 3 actions | Re-compose |
| 2 | `word_count` | Rendered note is **250 words or fewer** (quotes included) | Shrink the prose budget, trim quotes at boundaries, and re-compose with feedback |
| 3 | `verbatim_quotes` | Every quote is an **exact substring** of its source review's stored text and comes from the theme it illustrates | Replace the quote with the next candidate |
| 4 | `no_pii` | **No PII** anywhere in the rendered note, doc body, or email (regex detectors; reviews whose text contains the reviewer's own display name were already flagged at ingestion and are never quoted) | Replace the offending quote and re-compose |
| 5 | `action_themes` | Every action references one of the top 3 themes | Re-generate actions |
| 6 | `theme_count` | Theme count ≤ 7 in the run | Hard fail (bug) |
| 7 | `numbers` | Theme order, shares, the header count, and every percentage or count in the prose match the computed stats. Figures inside quotes are left as written | Re-compose |

Composition is capped at 3 attempts in total. If validation still fails, the run is marked `failed`, nothing is delivered, and a local `out/<run_id>/failure.md` explains why.

### 4.7 Rendering (`pulse/render/`)

Three outputs come from the same `PulseNote` through Jinja templates:

- `out/<run_id>/pulse.md`: the canonical local copy, also used for review. `note.json` stores the structured note so `pulse preview` can re-validate it without calling the LLM.
- **Doc payload**: Structured blocks (heading, paragraph, bullet list, quote) flattened to plain text for `append_to_google_doc`. Saved as `out/<run_id>/doc.json`.
- **Email payload**: Subject `Groww Weekly Pulse — 2026-W52`, a plain-text body with the full note inline, and the Doc link at the top. Saved as `out/<run_id>/email.txt`.

#### Pulse template (target ≤ 250 words)

```markdown
# Groww Weekly Pulse — Week of 21–27 Dec 2026
Reviews analysed: 5 Oct – 27 Dec 2026 · n=1,842 · English Play Store reviews, 8+ words

## Top themes
1. **Money movement & account access** (31%, ▲) — delays crediting bank after sell orders.
2. **App performance & reliability** (24%, ▲) — freezes/logouts 9:15–9:30.
3. **Customer support** (17%, ▼) — slow ticket resolution, bot loops.

## What users said
> "…verbatim excerpt…" — Play Store, ★1
> "…verbatim excerpt…" — Play Store, ★2
> "…verbatim excerpt…" — Play Store, ★2

## Three actions
1. **…** — … (Money movement & account access)
2. **…** — … (App performance & reliability)
3. **…** — … (Customer support)
```

### 4.8 Delivery via MCP (`pulse/deliver/`)

#### Design

```mermaid
sequenceDiagram
    participant R as Pulse runner
    participant C as MCP client (Python SDK)
    participant S as email-docs-mcp

    R->>C: deliver(PulseNote, run_id)
    C->>S: connect + list_tools()
    opt run has no doc_id
        C->>S: append_to_google_doc(document, text)
        S-->>C: document_id, url
        C-->>R: store doc_id, doc_url
    end
    opt run has no message_id
        C->>S: send_email(to=self, subject, body + doc link)
        S-->>C: message_id
        C-->>R: store message_id
    end
    R->>R: status=delivered
```

- **MCP server**: [email-docs-mcp](https://github.com/yadavatul5/email-docs-mcp), deployed at `https://email-docs-mcp.onrender.com/mcp`. It exposes `append_to_google_doc` and `send_email`.
- **MCP client role**: The pipeline connects over Streamable HTTP using the official `mcp` Python SDK and the bearer token in `MCP_AUTH_TOKEN`. Google OAuth is handled entirely by the MCP server. The pipeline never sees Google tokens.
- **Tool adapter layer**: A small adapter maps logical operations to concrete tools, so swapping servers only requires a config change:

```yaml
# config/mcp.yaml
servers:
  email_docs:
    url: https://email-docs-mcp.onrender.com/mcp
    connect_timeout_seconds: 120
    call_timeout_seconds: 150

operations:
  append_doc:
    server: email_docs
    tool: append_to_google_doc
    args_map: { document: document, content: text, tab_id: tab_id }
    result_map: { doc_id: document_id, doc_url: url }
  send_email:
    server: email_docs
    tool: send_email
    args_map: { to: to, subject: subject, body: body }
    result_map: { message_id: message_id }
```

- **Startup check**: `pulse doctor` connects to each server, calls `list_tools()`, and verifies that every mapped tool exists with compatible input and output schemas.
- **Idempotency**: `doc_id` and `message_id` are stored per `run_id` as soon as each step succeeds. Re-runs skip completed steps.
- **Unknown outcomes**: Each step is recorded in `pending_step` before the call. A timeout or `UNKNOWN_OUTCOME` leaves it set, and delivery stays blocked until `pulse deliver --resolve done|retry`.
- **Durable checkpoints**: When shared state is in use, `pending_step` is uploaded to GitHub before each MCP call. If that upload fails, the call is not made. A runner that dies mid-delivery therefore leaves the step pending instead of sending it twice.
- **Safety**: Only `send_email` may map a send tool. Email goes to the single address in `delivery.email_to`, and the server's `ALLOWED_RECIPIENTS` and `ALLOWED_DOC_IDS` limit what it can reach.
- **Doc organization**: One running document (`delivery.document`), with each week appended at the end. A `tab` parameter in the Doc URL selects the tab.
- **Consistency**: The hash of the appended note is stored in `delivered_hash`. If the note changes before the email goes out, delivery stops.

#### Alternative: agent-driven delivery

With `delivery.mode: agent`, the pipeline emits `out/<run_id>/delivery_request.json` and an MCP-capable agent (e.g. Cursor) makes the calls. `pulse deliver --resolve done|doc-only|retry` then records the result.

### 4.9 Web App (`frontend/`, `pulse/web/`)

The web app is a single-page React application served by the same Python process that runs the pipeline. `pulse serve` starts it at `http://127.0.0.1:8000`.

```mermaid
flowchart LR
    B[Browser<br/>React SPA] -->|/api| M[LocalOnly middleware]
    M --> A[app.py<br/>routes]
    A --> V[views.py<br/>read-only views]
    A --> J[jobs.py<br/>background pipeline job]
    A --> DL[deliver.py]
    A --> ST[state.py]
    V --> DB[(SQLite + out/)]
    J --> DB
```

#### Pages

| Route | Page | Contents |
|---|---|---|
| `/` | Weekly Pulse | The note for the selected week, summary stats and rating split, validation results and word count, delivery status, copy note, and **Deliver pulse** |
| `/themes` | Themes | All ranked themes, the "Other" count and its emerging terms, and a detail panel with the focus issue, weekly volume, and up to 12 anonymous reviews |
| `/history` | History | Weekly share of the top 3 themes across the latest window, and a table of past runs |
| `/pipeline` | Pipeline | Status of the four stages, run, resume, dry run, delivery, resolving an unclear delivery step, and system health |
| `/settings` | Settings | Sources, CSV/JSON import, analysis window, schedule, **Sync from GitHub**, delivery targets, and retention |

The selected week is kept in the `run` query parameter and the selected theme in `theme`, so views can be linked and reloaded. `PulseProvider` in `frontend/src/state.tsx` holds the run list and the active job, and polls the job every 1.5 seconds while it runs.

#### API

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/api/runs` | Run list, current week, and schedule |
| GET | `/api/runs/{run_id}` | Note, stats, validation, delivery status |
| GET | `/api/runs/{run_id}/themes` | Ranked themes and "Other" |
| GET | `/api/runs/{run_id}/themes/{theme_id}` | Theme detail and sample reviews |
| GET | `/api/runs/{run_id}/trends` | Weekly share of the top 3 themes |
| GET | `/api/runs/{run_id}/pipeline` | Stage status and the active job |
| GET | `/api/runs/{run_id}/dry-run` | Remaining stages and the MCP calls that would be made |
| POST | `/api/runs/{run_id}/deliver` | Deliver the note |
| POST | `/api/runs/{run_id}/resolve` | Settle an unclear delivery step (`done`, `retry`, `doc-only`) |
| GET, POST | `/api/jobs` | Read the active job, or start one (`run` or `resume`) |
| GET | `/api/health` | Config, database, and LLM checks |
| GET | `/api/health/delivery` | Delivery target and MCP server check |
| GET, PUT | `/api/settings` | Read settings, or change `window.weeks` (8–12) |
| POST | `/api/import?filename=…` | Import a CSV, JSON, or JSONL export up to 20 MB |
| POST | `/api/state/pull` | Replace local data with the shared snapshot |

Every other path serves `frontend/dist`, falling back to `index.html` for client-side routes.

#### Behavior

- **Jobs:** `JobRunner` runs ingest, analyze, and compose in one background thread. A job never delivers. Delivery is a separate, confirmed action.
- **One writer:** Jobs, delivery, resolution, imports, settings changes, and state syncs share one lock. A second write gets `409`.
- **Delivered weeks:** A week that has started delivery cannot be re-run from the app.
- **Validation:** The stored note is re-validated whenever it is shown, and **Deliver pulse** is enabled only for a validated note with no pending step.
- **Differences from `pulse run`:** Web jobs call the stages directly. They record progress in `runs.manifest_json` but do not write `out/<run_id>/manifest.json`, `logs/<run_id>.jsonl`, or the `evals` scorecard, and they do not apply the 8-week coverage check.
- **Settings:** Changing the window edits `config/pulse.yaml` locally. The recipient and Doc are read-only in the app.
- **Design:** The UI follows the Stitch mockups and design system in `stitch_groww_weekly_pulse_app/`. Inter and Material Symbols are bundled, so the app loads no external assets.

#### Access and privacy

- The server listens on `127.0.0.1` only and accepts only local `Host` headers.
- Writes need the `x-pulse-client: 1` header and a local `Origin`.
- Responses carry `X-Content-Type-Options: nosniff` and `X-Frame-Options: DENY`, and API responses are not cached.
- `views.py` never returns review keys, message IDs, or secrets. Sample reviews exclude PII-flagged reviews, and errors are PII-masked.
- Uploaded exports are read from a temporary directory that is deleted after import.

The app has no login. The public version runs in the read-only hosted mode described under [Hosting](#hosting).

---

## 5. Orchestration and Configuration

### CLI

| Command | What it does |
|---|---|
| `pulse ingest [--since --until]` | Fetch and import reviews, then normalize, scrub, and store them |
| `pulse analyze --run 2026-W52` | Local theme classification, selection of ≤7 themes, ranking. The window ends today for the current week and on that week's Sunday for earlier weeks; a re-run reuses the stored window |
| `pulse compose --run 2026-W52` | Quotes, actions, note, validation, and local render |
| `pulse deliver --run 2026-W52 [--dry-run] [--resolve done\|retry\|doc-only]` | Append to the Doc and send the email via MCP, or settle an unclear step |
| `pulse run [--run …] [--dry-run] [--resolve done\|retry]` | All of the above for the last completed ISO week, resuming from the last completed stage |
| `pulse preview --run …` | Print the rendered note and word count without delivering |
| `pulse serve [--port 8000]` | Serve the local web app |
| `pulse doctor` | Check config, LLM key, and MCP servers and tools |
| `pulse prune` | Apply the retention policy |
| `pulse state pull\|push\|status` | Sync local data with the shared GitHub state. `push` accepts `--init` and `--force` |
| `pulse eval --phase <0-4> [--runs N]` | Run a phase's evaluation and write a report |

Every stage is idempotent and keyed by `run_id`, so a failed stage can be resumed. Commands that take `--run` default to the last completed ISO week.

### `pulse run`

- **Resume:** A delivered week is skipped. A validated note, or a week whose delivery has started, goes straight to delivery. A consistent analysis goes to compose. A recorded ingest goes to analyze.
- **Ingest checks:** The run fails if no source succeeds, no reviews are fetched, or stored reviews cover fewer than 8 ISO weeks. A partial source is recorded and flagged in the manifest.
- **Failure:** The run stops, writes `out/<run_id>/failure.md`, and exits non-zero. Ingest, analyze, and compose failures mark the run `failed`. A delivery failure leaves it `validated`, so the next run only retries delivery.
- **Dry run:** `--dry-run` builds and validates the note and reports the MCP calls without making them.
- **Shared state:** A local `pulse run` without `--dry-run` holds the shared state for the whole run and saves it afterwards.

### Configuration (`config/pulse.yaml`)

```yaml
app:
  play_store_id: com.nextbillion.groww
  app_store_id: "1404871703"   # used from version 2
  country: in
  sources: [play_store]        # version 2: [play_store, app_store]
  languages: [en]
ingest:
  play_store: { lang: en, page_size: 200, max_pages: 100, page_delay_seconds: 1.0,
                max_attempts: 4, backoff_seconds: 2.0 }
  file_import: { directory: data/imports, source: file_import, columns: {…} }
window:
  weeks: 12            # 8–12 allowed
  week_start: monday
  timezone: Asia/Kolkata
analysis:
  max_themes: 7
  top_themes: 3
  min_confidence: 0.5
  min_theme_share: 0.03
  taxonomy: config/themes.yaml
  embedding_model: sentence-transformers/all-MiniLM-L6-v2
  recency_days: 14
  scoring: { semantic_weight: 0.8, agreement_weight: 0.2, semantic_floor: 0.35, semantic_ceiling: 0.65,
             praise_weight: 0.5, clause_bonus: 0.05, max_clause_bonus: 0.15, keyword_overflow: 0.15 }
  ranking_weights: { volume: 0.5, negativity: 0.3, recency: 0.2 }
note:
  max_words: 250
  quotes: 3
  actions: 3
llm:
  provider: groq
  model: openai/gpt-oss-120b
  temperature: 0.5
  reasoning_effort: low
  max_output_tokens: 1500
  max_attempts: 4
  backoff_seconds: 2.0
  timeout_seconds: 60
  limits: { requests_per_minute: 30, requests_per_day: 1000,
            tokens_per_minute: 8000, tokens_per_day: 200000 }
delivery:
  email_to: "<self-or-alias@example.com>"
  document: "https://docs.google.com/document/d/<id>/edit"
  mode: mcp_client      # mcp_client | agent
```

Unknown config keys are rejected. `PULSE_ROOT` overrides the project root. Secrets (the LLM API key and `MCP_AUTH_TOKEN`) come from environment variables or `.env`, which is git-ignored. On GitHub Actions they are repository secrets. **No Google credentials live in this project.** They belong to the MCP servers.

### Scheduling

The scheduler is **GitHub Actions**, defined in `.github/workflows/weekly-pulse.yml` in the repository.

- **When:** Every **Monday 09:00 IST** (`30 3 * * 1` UTC). GitHub may start scheduled jobs a little late.
- **What:** `pulse run --shared-state` for the ISO week that ended the day before. A run on Monday 4 Jan 2027 covers `2026-W53`.
- **Manual trigger:** `workflow_dispatch` accepts an optional `run_id`, a `dry_run` flag, and a `resolve` choice for an unclear delivery step. A dry run restores state but saves nothing.
- **Secrets:** `GROQ_API_KEY` and `MCP_AUTH_TOKEN` are Actions repository secrets. State access uses the job's `GITHUB_TOKEN` with `contents: write`.
- **Concurrency:** The workflow's concurrency group and the state lock allow one run at a time.
- **Dependencies:** `uv sync --locked --no-dev` with CPU-only PyTorch. The embedding model is cached between runs.
- **Logs:** `logs/` and any `failure.md` are uploaded as the `pulse-logs` artifact for 30 days.

```mermaid
flowchart LR
    CRON[Monday 09:00 IST] --> LOCK[Take state lock]
    LOCK --> PULL[Restore snapshot]
    PULL --> RUN[pulse run]
    RUN --> PRUNE[Prune old data]
    PRUNE --> PUSH[Save snapshot]
    PUSH --> UNLOCK[Release lock]
```

#### Shared state (`pulse/state.py`)

Actions runners start empty, so the database, `out/`, and `logs/` are packed into a snapshot and stored as assets of the `pulse-state` release.

- Snapshots are numbered (`state-00000001.tar.gz`). A new one is uploaded before older ones are removed, and the latest two are kept.
- State is saved after every scheduled run, including failed ones, and before each delivery call.
- A missing snapshot stops the run. State is created once with `pulse state push --init`.
- A `lock.json` asset prevents two processes from delivering at once and expires after two hours.
- Access goes through the `gh` CLI. The repository is taken from `PULSE_GITHUB_REPO`, then `GITHUB_REPOSITORY` on Actions, then the checkout's `origin` remote. The hosted app reads the public release anonymously over HTTPS.
- Restored snapshots may contain only `data/pulse.db`, `out/`, and `logs/`, and the database must pass an integrity check.
- `data/.state-base` records which snapshot the local data came from.

#### Local use alongside the scheduler

- `pulse state pull`, or **Sync from GitHub** in the web app's Settings, replaces local data with the shared snapshot and keeps the previous copy in `data/backup/`.
- Local delivery (`pulse deliver`, `pulse run`, or the web app) requires local data to be based on the latest snapshot. It takes the same lock and saves the result back to GitHub.
- Local ingest, analysis, and composition stay local until a delivery or `pulse state push` uploads them.
- Changes to `config/` reach the scheduler only after they are pushed to `main`.

### Hosting

A read-only version of the web app runs on a free Render web service at [groww-weekly-pulse-q95e.onrender.com](https://groww-weekly-pulse-q95e.onrender.com). GitHub Actions remains responsible for running and delivering the pipeline. See [`deployment-plan.md`](./deployment-plan.md).

- **Mode:** `PULSE_READONLY=1` makes `pulse serve` start `pulse/web/hosted.py` on `0.0.0.0:$PORT`.
- **Endpoints:** Only the read endpoints are registered. Every other `/api` request returns `404`, and unknown hosts get `403`.
- **Data:** The latest snapshot is downloaded anonymously on startup and refreshed in the background at most every 10 minutes. A failed refresh keeps the current copy. The hosted app never writes to GitHub.
- **Privacy:** The recipient and Doc link are returned as `null`, and responses carry security headers.
- **Frontend:** `/api/runs` returns `read_only: true`, which hides every control that changes data.
- **Performance:** Responses are cached per snapshot and computed by at most two worker threads.
- **Packaging:** `Dockerfile` builds the frontend and installs a reduced set of Python dependencies. `render.yaml` defines the service, which redeploys after CI passes on `main`.

---

## 6. Run Manifest and Observability

Each stage records its results in `runs.manifest_json`. `pulse run` copies that record to `out/<run_id>/manifest.json`:

```json
{
  "run_id": "2026-W52",
  "window": {"start": "2026-10-05", "end": "2026-12-27"},
  "sources": {"play_store": {"fetched": 1842, "status": "ok", "earliest_date": "2026-10-05"}},
  "ingest": {"status": "ok", "fetched": 1842, "duplicates": 32},
  "counts": {"after_dedupe": 1810, "pii_flagged": 41, "classified": 1798, "other": 212},
  "themes": [{"label": "Money movement & account access", "count": 520, "score": 0.41}],
  "analysis": {"taxonomy_version": "v1", "embedding_model": "sentence-transformers/all-MiniLM-L6-v2"},
  "llm": {"provider": "groq", "model": "openai/gpt-oss-120b", "prompt_versions": {"pick_quotes": "v2", "actions": "v2", "compose": "v2"}, "tokens": 12000},
  "validation": {"attempts": 1, "word_count": 238, "passed": true},
  "delivery": {"doc_url": "https://docs.google.com/…", "message_id": "…", "seconds": 4.2},
  "evals": {"gates": {"…": "…"}, "quality": {"…": "…"}, "drift": {"…": "…"}, "alerts": []}
}
```

- `pulse run` rewrites the manifest after every stage. A failed run adds a `failure` entry with the stage and reason.
- `evals` is the per-run scorecard from `eval.md` §5. Judge scores are added once the judge is calibrated.
- Structured logs are written as JSON lines to `logs/<run_id>.jsonl`. They hold stage events, timings, drift alerts, and PII-masked errors. Review text is never logged.
- Prompts are versioned files under `pulse/prompts/` and their versions are recorded in the manifest, so output changes can be traced.

---

## 7. Privacy and Compliance by Design

| Risk | Control |
|---|---|
| Reviewer identity leaks | Name, avatar, and user ID are dropped at the adapter boundary and never persisted. Raw store IDs are replaced by a sha256 `review_key`. |
| PII inside review text | Regex detectors flag the review. Flagged reviews are never quoted. A final PII scan runs on every outbound artifact. |
| Invented or edited quotes | Quotes are sliced from stored text by code using offsets, then checked with an exact-substring validator. |
| ToS violations | Public, unauthenticated sources only, with rate limiting. `FileImportSource` is the compliant fallback. |
| Credential handling | Google auth lives only inside the MCP servers. The project stores no Google tokens. |
| Shared state exposure | Snapshots hold public Play Store reviews, including PII-flagged text, and are pruned after 16 weeks. The hosted app never shows flagged reviews. |
| Web app exposure | The server is local-only, rejects foreign hosts and origins, and omits review keys, secrets, and PII-flagged reviews from its responses. |
| Accidental or duplicate email | One configured recipient, at most one send per run, and no automatic retries. The server also enforces `ALLOWED_RECIPIENTS`. |
| Data sent to the LLM | Theme classification sends nothing. For quotes, actions, and note prose, only review text (with detected PII spans replaced by `[redacted]` in the copy sent) and ratings are sent, never metadata. A provider with no-training-on-API-data terms is preferred. |

---

## 8. Project Structure

```
Groww Weekly Pulse/
├── .github/workflows/
│   ├── weekly-pulse.yml       # Monday 09:00 IST schedule
│   └── ci.yml                 # lint, tests, frontend and Docker builds
├── docs/
│   ├── problemStatement.txt
│   ├── problemStatement.md
│   ├── architecture.md
│   ├── implementation-plan.md
│   ├── eval.md
│   └── deployment-plan.md     # hosting the web app on Render
├── evals/                     # frozen datasets and evaluation reports
├── config/
│   ├── pulse.yaml
│   ├── themes.yaml            # candidate themes, keywords, examples
│   └── mcp.yaml
├── pulse/
│   ├── __init__.py
│   ├── cli.py                 # typer entrypoints
│   ├── run.py                 # run_id and window handling
│   ├── pipeline.py            # `pulse run`: orchestration, manifest, logs
│   ├── state.py               # shared state on GitHub
│   ├── retention.py           # `pulse prune`
│   ├── doctor.py              # `pulse doctor` checks
│   ├── web/
│   │   ├── app.py             # Starlette routes, middleware, static files
│   │   ├── hosted.py          # read-only hosted app for Render
│   │   ├── views.py           # read-only views for the frontend
│   │   └── jobs.py            # background pipeline jobs
│   ├── evaluation*.py         # `pulse eval --phase <n>` checks and reports
│   ├── config.py              # pydantic settings
│   ├── models.py              # RawReview, Review, Theme, PulseNote, …
│   ├── ingest/
│   │   ├── base.py            # ReviewSource protocol, name-in-text check
│   │   ├── pipeline.py        # runs every source and stores the result
│   │   ├── play_store.py
│   │   ├── app_store.py       # version 2 (not built)
│   │   └── file_import.py
│   ├── process/
│   │   ├── pipeline.py        # applies the processing steps
│   │   ├── normalize.py
│   │   ├── language.py        # length and language filters
│   │   ├── pii.py
│   │   ├── dedupe.py
│   │   └── window.py
│   ├── store/
│   │   ├── db.py              # connections and migrations
│   │   ├── reviews.py
│   │   ├── themes.py          # runs, themes, assignments
│   │   ├── delivery.py        # delivery state per run
│   │   └── schema.sql
│   ├── analysis/
│   │   ├── embed.py
│   │   ├── keywords.py        # clause splitting + keyword scoring
│   │   ├── themes.py          # classification + ≤7 selection
│   │   ├── rank.py
│   │   ├── topics.py          # focus topic per theme (topics.yaml)
│   │   ├── quotes.py
│   │   └── actions.py
│   ├── compose/
│   │   ├── composer.py
│   │   └── validate.py
│   ├── render/
│   │   ├── renderer.py
│   │   └── templates/{pulse.md.j2, email.txt.j2, doc.j2}
│   ├── deliver/
│   │   ├── mcp_client.py      # Streamable HTTP session management
│   │   ├── adapters.py        # logical op → MCP tool mapping
│   │   └── deliver.py
│   ├── llm/
│   │   ├── client.py          # provider-agnostic interface
│   │   ├── limits.py          # persistent request and token limits
│   │   └── providers/groq.py
│   └── prompts/               # v1 prompts are kept for history
│       ├── pick_quotes.v2.md
│       ├── actions.v2.md
│       └── compose.v2.md
├── data/
│   ├── imports/               # manual CSV/JSON exports (git-ignored)
│   ├── backup/                # previous local data after a state pull
│   └── pulse.db               # SQLite (git-ignored)
├── out/<run_id>/              # pulse.md, note.json, doc.json, email.txt, manifest.json, failure.md
├── logs/<run_id>.jsonl        # structured run logs (git-ignored)
├── frontend/
│   ├── src/
│   │   ├── main.tsx           # routes
│   │   ├── api.ts             # typed API client
│   │   ├── state.tsx          # run selection and job polling
│   │   ├── pages/             # WeeklyPulse, Themes, History, Pipeline, Settings
│   │   └── components/        # Layout, DeliverModal, shared UI
│   ├── dist/                  # build output (git-ignored)
│   └── vite.config.ts         # dev server proxies /api to port 8000
├── stitch_groww_weekly_pulse_app/  # UI mockups and design system
├── tests/
│   ├── fixtures/              # anonymized sample reviews
│   ├── test_pii.py
│   ├── test_quotes_verbatim.py
│   ├── test_validate.py
│   ├── test_themes.py
│   ├── test_rank.py
│   ├── test_deliver_mcp.py    # fake MCP server
│   ├── test_pipeline.py       # end-to-end `pulse run`, resume, retention
│   ├── test_state.py          # shared state and delivery checkpoints
│   ├── test_web.py            # web API
│   └── test_hosted.py         # read-only hosted mode
├── .env.example
├── Dockerfile                 # image for the hosted app
├── .dockerignore
├── render.yaml                # Render Blueprint
├── pyproject.toml
├── uv.lock
└── README.md
```

---

## 9. Testing Strategy

| Level | What | How |
|---|---|---|
| Unit | PII detectors (emails, phones, PAN, Aadhaar, UPI), normalization, dedupe, window math, ranking formula | Table-driven `pytest` |
| Guardrails | Verbatim substring check, word count, exact-3 rules, unsupported-number check | Adversarial fixtures (paraphrased quotes, 260-word notes, PII in quotes) |
| Theme classification | Keyword matching, clause weighting, primary-theme choice, the theme cap | Fixture reviews with a fake embedder for unit tests, plus `golden_themes` for accuracy |
| LLM stages | Quote selection, actions, composition | Recorded responses for deterministic CI, plus a small live "smoke" suite run manually |
| Delivery | MCP adapter mapping, at-most-once delivery, partial failures and unknown outcomes | An in-process **fake MCP server** exposing `append_to_google_doc` and `send_email` |
| End-to-end | `pulse run` on a fixture dataset with delivery in `--dry-run` mode | Asserts that `pulse.md` passes all validators and the manifest is complete |
| Shared state | Snapshot round trips, locking, stale local data, delivery checkpoints | An in-memory stand-in for the GitHub release |
| Web API | Views, jobs, delivery, imports, settings, request filtering | `tests/test_web.py` with Starlette's test client |
| Frontend | Types and build | `npm run build` in CI, plus manual checks in the browser |
| Hosted mode | Read-only routes, host allowlist, refresh, hidden details, health check | `tests/test_hosted.py` |
| CI | Lint, tests, the frontend build, and the Docker image on every push to `main` and every pull request | `.github/workflows/ci.yml` |

---

## 10. Implementation Roadmap

| Phase | Scope | Exit criteria |
|---|---|---|
| **0. Setup** | Python 3.11 via `uv`, repo skeleton, config, SQLite schema, `pulse doctor` | `pulse doctor` passes for config and LLM |
| **1. Ingestion** | Play Store and file import adapters, normalize, PII, dedupe, window | 8–12 weeks of Play Store reviews stored, with zero PII fields persisted |
| **2. Themes** | Theme taxonomy, keyword rules, local embeddings, classification, selection of ≤7 themes, ranking | Identical assignments on two consecutive runs, and classification targets met on `golden_themes` |
| **3. Note** | LLM client, quote selection (offset-based), actions, composer, validator, local render | `pulse preview` produces a valid note of 250 words or fewer |
| **4. Delivery** | Connect to `email-docs-mcp`, adapter mapping, at-most-once delivery | The pulse is appended to the Google Doc and an email (to self) contains the note and a link |
| **5. Hardening** | Tests, retries, manifest, retention, GitHub Actions schedule | Weekly unattended run, failures produce `failure.md` and no partial delivery |
| **5A. Web app** | React frontend and Starlette API for browsing, running, and delivering pulses | Every page works on real data and the API exposes no review keys or PII |
| **5B. Deployment** | Host a read-only web app on Render's free tier | The hosted app shows the latest shared state and accepts no writes |
| **6. App Store (version 2)** | `AppStoreSource` (RSS feed if it returns data, otherwise `FileImportSource` with an iOS column mapping), enable `app_store` in `sources` | Pulse covers both stores, and the manifest reports counts per store |

---

## 11. Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Play Store public data access changes or is rate-limited | Missing data | Backoff, partial-source runs, `FileImportSource` fallback |
| Version 1 is Play Store only | iOS users' feedback is missing from the pulse | The pulse header states "Play Store" as its source. App Store is added in Phase 6 |
| App Store RSS feed returns no entries (observed 27 Dec 2026) | Blocks version 2 iOS ingestion | Re-test the feed before starting Phase 6. Fall back to a manual public export via `FileImportSource` |
| App Store RSS only returns about 500 recent reviews (if it recovers) | Shorter iOS history | Ingest weekly and accumulate in SQLite, so history builds up over time |
| A new issue falls outside the fixed taxonomy | The issue is hidden in "Other" | Review the distinctive terms in "Other" each week and extend `config/themes.yaml` |
| Keyword rules misfire or miss wording | Lower classification accuracy | Tune keywords, examples, and thresholds on the tuning split of `golden_themes`, and confirm on the held-out split |
| LLM exceeds 250 words or invents numbers | Guardrail failures | Structured output, numbers filled by code, a validator retry loop with feedback |
| MCP server tool names or schemas differ | Delivery breaks | Adapter mapping config, `pulse doctor` schema check |
| MCP OAuth token expires | Delivery fails | Renew the token on the MCP server; the run stays `validated` and delivery can be retried |
| Play Store limits requests from GitHub's servers | Scheduled ingest fails | The run fails before delivery and GitHub reports the failed workflow. Fall back to `FileImportSource` |
| A runner dies during delivery | Outcome unknown | The pending step was checkpointed first, so the next run stops until it is resolved |
| Local and scheduled copies diverge | Duplicate delivery | Local delivery must start from the latest snapshot and holds the shared lock |
| The hosted web app is public | Anyone with the URL can read it | The hosted app is read-only and hides the recipient and Doc link (see `deployment-plan.md`) |
| GitHub rate-limits anonymous API requests from Render | The hosted app cannot list snapshots | It falls back to the public release page |
| GitHub disables the schedule after 60 days without repository activity | No weekly pulse | Re-enable the workflow from the Actions tab |
| GitHub delays a scheduled job | The pulse arrives after 09:00 | Accepted for a weekly digest |
| Hinglish or code-mixed reviews slip past the language filter | Weaker classification | Hinglish word list alongside `langdetect`; reviews that remain and match no theme go to "Other" |

---

## 12. Open Decisions

1. **Play Store sourcing method**: confirm that the public-listing library approach is acceptable under ToS, or rely on manual exports through `FileImportSource`.

Resolved:
- Delivery uses `email-docs-mcp`: one running Google Doc with each week appended, and an email to your own Gmail address.
- Groww iOS App Store ID is `1404871703` (India storefront).
- Version 1 runs on **Play Store reviews only**. App Store ingestion moves to version 2 (Phase 6), either through Apple's RSS feed if it recovers or through a manual public export.
- Theme classification uses a fixed taxonomy with keyword rules and local `sentence-transformers` embeddings, and no LLM.
- The LLM is **Groq `openai/gpt-oss-120b`**, limited to 30 RPM, 1K RPD, 8K TPM, and 200K TPD.
- The theme limit is **7**, so every candidate theme, including Feature requests & usability, can be kept.
- Scheduling runs on **GitHub Actions** every Monday at 09:00 IST, covering the week that just ended.
- The web app is a React single-page app served by a Starlette API in the same process.
- A read-only web app is hosted on **Render**, with GitHub Actions kept as the scheduler. The repository is public, so the hosted app reads state without a token.
