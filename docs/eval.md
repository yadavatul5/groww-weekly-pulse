# Groww Weekly Pulse — Evaluation Plan

> Companion to [`problemStatement.md`](./problemStatement.md), [`architecture.md`](./architecture.md), and [`implementation-plan.md`](./implementation-plan.md). This document defines **how each phase is evaluated**: what is measured, how, against which data, and what threshold counts as a pass.

**Scope:** Version 1 (Phases 0–5) evaluates **Play Store reviews only**. Phases 5A and 5B cover the web app and its deployment. Phase 6 extends the same evals to the App Store.

---

## 1. Evaluation Principles

1. **Two kinds of metrics.**
   - **Gates** are hard pass/fail. A phase cannot be closed, and a weekly pulse cannot be delivered, if any gate fails. Examples: verbatim quotes, ≤250 words, zero PII.
   - **Quality metrics** are scored against targets. Missing a target means a tuning task, not a blocked release, unless it falls below the stated minimum.
2. **Frozen data for comparisons.** Prompt, model, taxonomy, or threshold changes are evaluated on the same frozen datasets, so before/after numbers are comparable.
3. **Humans set the bar; automation keeps it.** Human ratings define quality for themes, quotes, and actions. An LLM judge is used for weekly automation only after it agrees with human ratings (§3.3).
4. **Every eval is reproducible.** `pulse eval --phase <n>` runs the automated part and writes a report. Human reviews use the rubrics in §3 and are saved next to the report.
5. **Privacy applies to eval data too.** Eval datasets contain anonymized review text only. No usernames, and no real PII in synthetic cases (use clearly fake values).

---

## 2. Eval Datasets

All datasets live under `evals/data/` and are versioned (`v1`, `v2`, …). A dataset change is a version bump. Only the synthetic `pii_cases` dataset is committed. The others hold real review text and stay local, so evaluations that need them run locally.

| Dataset | Contents | Size | Built in | Used by |
|---|---|---|---|---|
| `pii_cases.v1.jsonl` | Synthetic text with labeled PII spans: emails, Indian phones, PAN, Aadhaar, UPI IDs, URLs, account/order numbers, and reviewer-name-in-text. Includes hard negatives such as prices (`₹1,00,000`), dates, app versions, and stock quantities | ~200 cases (≥15 per PII type, ≥60 negatives) | Phase 1 | Phases 1, 3, 5 |
| `play_snapshot.v2.jsonl` | A frozen snapshot of one real ingest (12 weeks), already processed and PII-flagged: English reviews of 8+ words with emoji removed | Full window | End of Phase 1 | Phases 2–5 |
| `golden_themes.v1.jsonl` | 250 reviews sampled from `play_snapshot` (stratified by rating and week), each **hand-labeled** with a candidate theme from `config/themes.yaml`, or `other`. Split into 100 for tuning and 150 held out, stratified by theme. PII-flagged reviews are excluded | 250 | Phase 2 (once the taxonomy is drafted) | Phase 2, regressions |
| `language_sample.v1.jsonl` | 100 reviews hand-labeled `en` / `hinglish` / `other` | 100 | Phase 1 | Phase 1 |
| `bad_notes.v1/` | Pulse notes with **one seeded defect each**: paraphrased quote, 251+ words, PII in a quote, 2 or 4 actions, an action citing a non-top theme, a wrong percentage, 8 themes in the run | ≥3 per defect type (~25) | Phase 3 | Phase 3, regressions |
| `good_notes.v1/` | Valid notes that must pass the validator | ~15 | Phase 3 | Phase 3 (false-reject rate) |
| `human_ratings/` | Saved human rubric scores per eval round | Growing | Phases 2–3 onward | Judge calibration |

Current sizes: `pii_cases.v1` 212 cases, `play_snapshot.v2` 1,393 reviews, `golden_themes.v1` 250, `language_sample.v1` 100, `bad_notes.v1` 25, and `good_notes.v1` 15. `human_ratings/` has not been created yet.

**Building `golden_themes`:** Two people label the same first 50 reviews independently. If their agreement (Cohen's kappa) is below 0.6, refine the theme definitions and relabel before labeling the rest. The human-human kappa is recorded as the **ceiling** for classifier agreement. Keywords, examples, and thresholds are tuned only on the tuning split, and reported scores come from the held-out split. Reviews in `golden_themes` are never copied into the taxonomy's `examples`.

**Current status:** `golden_themes.v1` was labeled by the coding assistant during Phase 2. The second labeler and the human-human kappa are still pending.

---

## 3. Shared Rubrics and Methods

### 3.1 Human rubrics (1–5 scale)

| Rubric | 1 | 3 | 5 |
|---|---|---|---|
| **Theme label quality** | Vague ("Issues") or not Groww-relevant | Understandable but broad ("App problems") | Names a clear Groww product area ("Charges & brokerage") |
| **Theme distinctness** | Heavy overlap with another theme | Some reviews could fit two themes | Clear boundaries; a reader could classify a new review |
| **Quote representativeness** | Off-theme or an outlier | On theme, but a weak example | Captures the typical complaint of the theme in the user's own words |
| **Quote readability** | Fragment, unclear without context | Understandable with effort | Self-contained, reads naturally |
| **Action groundedness** | Not traceable to any theme evidence | Loosely related to a theme | Directly addresses the evidence in its theme |
| **Action specificity** | Generic ("improve the app") | A direction without a concrete step | A concrete, testable next step with an obvious owner |
| **Action feasibility** | Unrealistic or out of scope | Feasible but large | Doable within one or two sprints |
| **Note scannability** | Hard to find the point | Readable with some effort | Takeaways clear in under 60 seconds |

### 3.2 Reviewer setup
- At least **2 reviewers** for each human eval round. Ideally one is from Product or Support (the target audience).
- Reviewers see the note and the evidence (sampled reviews per theme), but not the prompt, model name, or taxonomy rules.
- Each score is saved to `evals/human_ratings/<round>.csv` with the reviewer initials and timestamp.
- The web app's Weekly Pulse and Themes pages can be used to show the note and its evidence.

### 3.3 LLM-as-judge (for automating rubric checks)
- The judge uses a different prompt from generation (and ideally a different model), a fixed rubric, evidence included in the prompt, and outputs a score plus a one-line justification.
- **Calibration gate:** On 30 items with human scores, the judge's scores must be within ±1 of the human average for ≥85% of items, with Spearman correlation ≥0.6. Until it passes, rubric checks stay human-only.
- Re-calibrate whenever the judge prompt or model changes.

---

## 4. Phase-by-Phase Evaluation

Each phase lists **gates** (must pass) and **quality metrics** (targets). Thresholds marked "min" are the floor below which the phase does not close.

### Phase 0 — Setup & Foundations

**Question answered:** Is the foundation correct and safe to build on?

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Invalid config rejected | Gate | Unit tests: `weeks` outside 8–12, `max_themes > 7`, `max_words > 250`, unknown source, a send tool mapped outside `send_email` | 100% rejected with a clear error |
| `run_id` / window correctness | Gate | Compare against Python `date.isocalendar()` for every day of 2026–2028 in `Asia/Kolkata`, including `2026-W53` → `2027-W01` | 100% match |
| Schema has no identity columns | Gate | Test inspects `PRAGMA table_info` for every table against a denylist (`user`, `name`, `avatar`, `device`, `email`) | 0 matches |
| `pulse doctor` accuracy | Gate | Break each dependency (missing config, read-only DB, no LLM key) and confirm doctor reports exactly that failure | 100% correct diagnosis |
| Lint and tests | Gate | `ruff`, `pytest` | Clean |

**Evidence for closing the phase:** test output and a `pulse doctor` screenshot or log.

---

### Phase 1 — Ingestion & Processing

**Question answered:** Do we hold a complete, clean, PII-safe picture of the last 8–12 weeks of Play Store reviews?

#### Coverage and integrity

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Window coverage | Gate | `MIN(review_date)` ≤ `window_start`, or the source is marked `partial` with the earliest date reported | Covered, or honestly reported as partial |
| Weeks covered | Gate | Distinct ISO weeks with reviews in the window | ≥ 8 |
| Daily gaps | Quality | Longest run of consecutive days with zero reviews | ≤ 2 days (Groww gets reviews daily; a longer gap suggests a pagination bug) |
| Field validity | Gate | `rating ∈ 1..5`, non-empty `text`, parseable `review_date` within the window | 100% |
| Duplicates | Gate | Duplicate `review_key` or duplicate normalized-text hash among stored rows | 0 |
| Idempotency | Gate | Run `pulse ingest` twice and compare row counts and a checksum of the table | No change on the second run |
| Normalization preserves text | Gate | For 200 random reviews, the stored text differs from the source only in whitespace, zero-width characters, and removed emoji | 100% |

#### PII and identity

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Identity fields persisted | Gate | Search the DB file and logs for every `userName` seen during a fixture ingest | 0 hits |
| PII detector recall | Gate | On `pii_cases`: share of labeled PII cases flagged | ≥ 98% (min), target 100% |
| PII detector precision | Quality | On `pii_cases`: share of flags that are real PII (hard negatives matter most) | ≥ 95% |
| Reviewer-name-in-text check | Gate | Fixture reviews containing the reviewer's own name | 100% flagged |
| Manual PII audit | Gate | A human reads 100 random **unflagged** stored reviews and looks for PII the detectors missed | ≤ 1 miss. Any miss becomes a new detector rule and a new `pii_cases` entry |

#### Filters

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Length, emoji, and English filters | Gate | Every stored review has at least 8 words, contains no emoji, and is detected as English | 100% |
| Language filter accuracy | Quality | Against `language_sample`: English kept and everything else discarded | ≥ 90% |
| Hinglish discarded | Quality | Share of hand-labeled Hinglish reviews discarded | ≥ 85% |

**Evidence for closing the phase:** the `pulse eval --phase 1` report, the manual PII audit sheet, and freezing `play_snapshot.v2`.

---

### Phase 2 — Theme Analysis

**Question answered:** Are the themes real, distinct, correctly assigned, stable, and ranked sensibly?

#### Structure

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Theme count | Gate | Count of named themes in the run | ≤ 7 |
| "Other" not ranked | Gate | `other` never appears in `themes` ranking | Always |
| Full assignment | Gate | Every in-window review has exactly one `review_themes` row | 100% |
| "Other" share | Quality | Share of negative (1–2★) reviews assigned to `other`. The overall share is reported but has no limit, because generic praise belongs in `other` | ≤ 20% (min ≤ 30%) |
| Smallest theme | Quality | Share of the smallest named theme | ≥ 3%. Smaller candidates are dropped during selection |

#### Classification quality (on the held-out split of `golden_themes`)

F1 and kappa use the classifier's assignments across the full candidate taxonomy, before the 7-theme cap is applied.

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Macro-F1 vs human labels | Quality | Classifier labels vs gold labels across all themes plus `other` | ≥ 0.75 (min 0.65) |
| Per-theme F1 | Quality | F1 for each named theme | ≥ 0.60 for every theme |
| Classifier-human kappa | Quality | Cohen's kappa between classifier and gold labels, compared with the human-human ceiling from §2 | ≥ 0.6 and within 0.15 of the human ceiling |
| Top-3 theme precision | Gate | Share of reviews assigned to each top-3 theme that a human agrees belong there (sample 30 per theme). `pulse eval --phase 2` also reports an automated estimate from the held-out golden labels | ≥ 80% per top-3 theme |

#### Theme quality

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Label quality | Quality | Human rubric (§3.1) | Average ≥ 4.0 |
| Distinctness (human) | Quality | Human rubric (§3.1) | Average ≥ 4.0 |
| Distinctness (automatic) | Quality | Max cosine similarity between theme centroids (embedding space) | < 0.85 |
| Groww relevance | Quality | Reviewer answers "would a Groww PM recognise this as a real issue area?" for each theme | 100% yes |

#### Stability and ranking

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Top-3 stability | Gate | Run `pulse analyze` 3 times on `play_snapshot` | Identical top-3 labels and order in all 3 runs |
| Assignment stability | Quality | Adjusted Rand Index of assignments between runs | 1.0 (identical assignments) |
| Week-over-week continuity | Quality | Share of last week's kept themes reused when the data hasn't shifted (simulate by re-running on an overlapping window) | ≥ 80% |
| Ranking math | Gate | Unit test against a hand-computed fixture | Exact match |
| Ranking sanity | Quality | Human agrees the #1 theme is the most important issue in the evidence | Yes, for both reviewers |

#### Cost and performance

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| No LLM calls | Gate | Run `pulse analyze` with network access blocked, after the embedding model is cached | Completes successfully |
| Analysis time | Quality | Wall-clock time for `pulse analyze` on a full window with an empty embedding cache | < 5 minutes |
| PII in emerging-issue terms | Gate | Fixture run with PII-flagged reviews in `other` | 0 PII terms listed |
| Golden reviews absent from examples | Gate | Compare `golden_themes` text with the taxonomy's examples | 0 |

**Evidence for closing the phase:** the eval report, the confusion matrix against `golden_themes`, the human rubric sheet, and freezing the `config/themes.yaml` version used to label `golden_themes.v1`.

---

### Phase 3 — Pulse Composition

**Question answered:** Is the note correct, faithful, useful, and within every constraint?

#### Hard constraints (checked on every generated note)

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Section counts | Gate | Exactly 3 themes, 3 quotes, 3 actions | 100% |
| Word count | Gate | Rendered note, quotes included | ≤ 250 |
| Verbatim quotes | Gate | Each quote (ellipsis removed, split at cuts) is an exact substring of its stored review | 100% |
| Quote–theme alignment | Gate | Each quote's review is assigned to the theme it illustrates | 100% |
| PII in output | Gate | Regex detectors on the rendered note, doc payload, and email payload | 0 hits |
| Number faithfulness | Gate | Every percentage and count in the text matches computed stats | 100% |
| Action–theme links | Gate | Each action references a top-3 theme | 100% |
| PII masking in LLM input | Gate | Inspect recorded LLM requests in a fixture run containing PII | 0 unmasked PII spans |

#### Validator effectiveness

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Defect recall | Gate | Share of `bad_notes` the validator rejects, with the correct reason | 100% |
| False-reject rate | Quality | Share of `good_notes` wrongly rejected | ≤ 5% |
| First-attempt pass rate | Quality | Share of runs passing validation without a retry (over 10 runs on `play_snapshot`) | ≥ 80% (min 60%) |
| Final pass rate | Gate | Share of runs passing within 3 attempts | ≥ 95% |
| Tokens per run | Quality | From the manifest | Record a baseline; alert at > 1.5× baseline |

#### Content quality (human, then the calibrated judge)

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Quote representativeness | Quality | Rubric §3.1, per quote | Average ≥ 4.0, no quote below 3 |
| Quote readability | Quality | Rubric §3.1, per quote | Average ≥ 4.0 |
| Action groundedness | Quality | Rubric §3.1, per action | Average ≥ 4.0, no action below 3 |
| Action specificity | Quality | Rubric §3.1 | Average ≥ 4.0 |
| Action feasibility | Quality | Rubric §3.1 | Average ≥ 3.5 |
| Action distinctness | Quality | No two actions address the same fix (human yes/no) | 100% |
| One-liner faithfulness | Gate | Each theme one-liner is supported by the theme's sampled reviews (human, or judge with evidence) | 0 unsupported claims |
| Scannability | Quality | Rubric §3.1, plus a timed read: a reviewer states the top issue and one action after reading | ≥ 4.0 and < 60 seconds |

**Evidence for closing the phase:** the validator report on `bad_notes` and `good_notes`, 10-run pass-rate stats, the human rubric sheet for at least 3 generated notes, and judge calibration results if the judge is used.

---

### Phase 4 — MCP Delivery

**Question answered:** Does the right content reach Google Docs and Gmail, through MCP only, safely and idempotently?

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Doc content fidelity | Gate | Check the text sent to the fake server, and read the real doc manually, against the rendered pulse | Identical text; headings, lists, and quotes preserved |
| Doc target | Gate | The pulse is appended to `delivery.document` and starts with the week's heading | Correct |
| Email correctness | Gate | Recipient = `delivery.email_to` only, subject correct, body contains the doc link and the full note | Correct |
| Link works | Gate | The doc link in the email opens the right doc | Yes |
| Unknown outcomes | Gate | The fake MCP server returns `UNKNOWN_OUTCOME` | No further calls until resolved |
| Idempotency | Gate | Run `pulse deliver` 3 times for the same `run_id` | Exactly 1 doc append and 1 email |
| MCP-only integration | Gate | Code search for Google API client libraries, OAuth flows, and `googleapis.com` calls in `pulse/` | 0 hits |
| No credentials in repo | Gate | `pulse eval --phase 4` scans the working tree for Google and Groq credential patterns and the configured secrets. A history scan (e.g. `gitleaks`) is a separate manual check | 0 findings |
| Live MCP server | Gate | Connect to `email-docs-mcp` and check the mapped tools | Connected, tools mapped |
| Partial-failure safety | Gate | Fake MCP server fails the email after the doc append | Run status stays `validated` (not `delivered`). A retry sends the email without appending to the doc again |
| Doctor coverage | Gate | Remove or rename a mapped tool on the fake server | `pulse doctor` reports the exact missing tool |
| Delivery time | Quality | Wall-clock time for `pulse deliver` | < 60 seconds |

**Evidence for closing the phase:** fake-server test output, screenshots of the real doc and email, and the secret scan output.

---

### Phase 5 — Hardening & Scheduling

**Question answered:** Can the pipeline run weekly, unattended, and fail safely?

#### End-to-end reliability

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Backfill success | Gate | Run `pulse run --run <id>` for the 4 previous ISO weeks in an isolated copy with a fake MCP server | 4/4 delivered, or failures handled per the matrix below |
| Scheduled runs | Gate | Two consecutive scheduled (or `workflow_dispatch`) GitHub Actions weekly runs | Both delivered without manual steps |
| Shared state | Gate | Inspect the `pulse-state` release after a run, and re-trigger the same week | Snapshot saved after success and failure; no duplicate delivery |
| Private and safe snapshots | Gate | Use a public repository, and restore a snapshot with unexpected entries | Both refused |
| Stale local state | Gate | Deliver locally from data older than the shared snapshot | Refused before any MCP call |
| Delivery checkpoint | Gate | Observe the shared snapshot during delivery | `pending_step` is saved before each MCP call |
| End-to-end runtime | Quality | Wall-clock time for `pulse run` | < 15 minutes |
| Cost per run | Quality | LLM tokens × price from the manifest | Within the agreed budget (set after Phase 3 baseline) |
| Manifest completeness | Gate | JSON schema check on `manifest.json` | All required fields present |

#### Failure-injection matrix

Each scenario must end with: **no doc changes and no email sent**, `failure.md` written, non-zero exit code, and a clear reason in the logs.

| Scenario | How injected | Expected outcome |
|---|---|---|
| Play Store unreachable | Block the network or mock timeouts | Run fails at ingest |
| Window not fully covered | Lower the max-pages guard | Source marked `partial` with the earliest date in the manifest and a drift alert. Fails at ingest if stored reviews cover fewer than 8 ISO weeks |
| Invalid LLM key | Wrong key in `.env` | Fails at compose |
| Invalid theme taxonomy | Malformed `config/themes.yaml` | Fails at analyze with a clear config error |
| LLM returns malformed JSON | Mock responses | Retries, then fails cleanly |
| Validator keeps failing | Set `max_words` to 50 temporarily | 3 attempts, then `failure.md` with the reasons |
| MCP server down | Stop the server | Run stays `validated`; `pulse deliver` retry succeeds later |
| MCP auth expired | Revoke the token | Same as MCP server down, with an auth hint in `failure.md` |
| Crash mid-run | Kill the process during compose | The next `pulse run` resumes from the last completed stage |
| Missing shared state | Start a scheduled run with no snapshot | Fails before any stage runs |
| Checkpoint upload fails | Fail the snapshot upload before an MCP call | No MCP call is made |

#### Hygiene

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| PII in logs | Gate | Run the PII detectors and the fixture usernames over `logs/` after a full run | 0 hits |
| Review text in INFO logs | Gate | Search INFO-level log lines for review text from the run | 0 hits |
| Retention | Gate | Seed reviews older than 16 weeks, then run `pulse prune` | All removed, newer rows untouched |
| Test coverage | Gate | `pytest --cov` on `process/`, `compose/validate.py`, `analysis/quotes.py`, `deliver/` | ≥ 80% |
| Version 1 acceptance checklist | Gate | `implementation-plan.md` checklist | All ticked |

**Evidence for closing the phase:** the failure-matrix results table, the two delivered weekly runs (links), the coverage report, and the completed acceptance checklist.

---

### Phase 5A — Web App

**Question answered:** Does the web app show the same results as the pipeline, and can it run and deliver a week safely?

#### API

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Data fidelity | Gate | Compare the API's note, theme shares, and validation results with `pulse preview` and `pulse analyze` for the same run | Identical |
| No review keys or secrets | Gate | Search API responses for `review_key`, message IDs, and configured secrets | 0 hits |
| No PII shown | Gate | Seed PII-flagged reviews and inspect theme samples and error messages | 0 flagged reviews shown; errors masked |
| Request filtering | Gate | Send requests with a foreign host, a foreign origin, or no `x-pulse-client` header | All rejected with `403` |
| One writer at a time | Gate | Start a second job or write while one is running | `409` |
| Jobs never deliver | Gate | Run a full job against the fake MCP server | 0 MCP calls |
| Delivered weeks locked | Gate | Try to re-run a week that has started delivery | Refused |
| Delivery through the API | Gate | Deliver, dry run, and resolve through the API with the fake MCP server | Same behavior as `pulse deliver` |
| Shared state | Gate | Sync from GitHub, and deliver from stale data | Sync replaces local data; stale delivery is refused |
| Import handling | Gate | Upload valid, invalid, oversized, and unsupported files | Valid files imported, others rejected, temporary files removed |
| Settings validation | Gate | Set `weeks` outside 8–12 | Rejected; valid changes touch only that value |

#### Frontend

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Build | Gate | `npm run build` in CI | Passes |
| Main flows | Gate | In a browser: browse a pulse, open a theme, switch weeks, run and resume the pipeline, dry run, deliver, resolve a pending step, import a file, sync state | All work end to end |
| Empty and error states | Gate | Open the app with no runs, with a failed run, and with the server stopped | A clear message in each case |
| Deep links | Gate | Reload `/themes?run=…&theme=…` | Same view restored |
| Responsive layout | Quality | Check each page at desktop and mobile widths | No overflow or clipped controls |
| Accessibility | Quality | Keyboard navigation, visible focus, and labelled controls | Usable without a mouse |
| Readability | Quality | A reviewer finds the top issue and one action on the Weekly Pulse page | < 60 seconds |

**Evidence for closing the phase:** `tests/test_web.py` output, a passing frontend build, and notes from the browser walkthrough.

---

### Phase 5B — Deployment on Render

**Question answered:** Does the hosted read-only app show current data and stay stable on the free tier?

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| Read-only | Gate | Call every write and pipeline endpoint | `404` |
| Data fidelity | Gate | Compare hosted read endpoints with local mode | Identical, apart from hidden fields |
| Hidden details | Gate | Search API responses for the recipient, Doc link, and secrets | 0 hits |
| Fail-closed startup | Gate | Start read-only mode without `PULSE_GITHUB_REPO` | Startup fails |
| Host check | Gate | Send a foreign `Host` | `403` |
| State freshness | Gate | Save a newer snapshot from Actions | The app loads it on the next refresh |
| Failed refresh | Gate | Make GitHub unavailable after startup | Current data is still served |
| Health check | Gate | Call `/healthz` | `200` within 5 seconds |
| Image hygiene | Gate | Inspect the built image | No `.env`, database, eval datasets, or PyTorch |
| Memory | Quality | Peak memory while browsing | < 400 MB |
| Page load | Quality | Time to show the Weekly Pulse page on a warm service | < 3 seconds |

**Evidence for closing the phase:** the smoke test in `deployment-plan.md` and the next weekly run visible in the hosted app.

---

### Phase 6 — App Store (Version 2)

**Question answered:** Do iOS reviews flow in correctly without degrading anything that already works?

| Metric | Type | How measured | Threshold |
|---|---|---|---|
| All Phase 1 gates, for iOS | Gate | Re-run the Phase 1 evals on App Store data | Same thresholds |
| Store attribution | Gate | Every review and every quote carries the correct `source`, and the pulse header lists both stores | 100% |
| No cross-store duplicates | Gate | Same review text appearing under both stores (e.g. from a file import mix-up) | 0 |
| Golden set extended | Gate | Add ≥ 75 hand-labeled iOS reviews to `golden_themes.v2` | Done |
| Classification on iOS | Quality | Macro-F1 on the iOS slice of `golden_themes.v2` | Within 0.05 of the Play Store slice |
| No regression | Gate | Phase 2–3 metrics on the Play Store slice compared with version 1 | No gate fails, and quality metrics drop by no more than 0.05 |
| Per-store counts | Gate | Manifest reports counts per store | Present |

---

## 5. Ongoing Evaluation (After Launch)

### Per-run automatic scorecard
Every `pulse run` writes `evals` fields into `manifest.json`, and a run cannot be delivered if any gate fails. Jobs started from the web app are validated the same way but do not record this scorecard yet.

```json
"evals": {
  "gates": {"theme_count_le_7": true, "word_count": 238, "verbatim_quotes": true, "pii_hits": 0, "numbers_match": true, "counts_3_3_3": true, "action_themes": true},
  "quality": {"negative_other_share": 0.14, "first_attempt_pass": true, "tokens": 12000, "runtime_s": 180},
  "drift": {"top3_changed_vs_last_week": 1, "themes_changed_vs_last_week": 0, "review_volume_change_pct": 12},
  "alerts": []
}
```

Drift values are `null` when there is no previous week to compare with. `judge_scores` will be added to `quality` once the judge is calibrated.

### Drift alerts
Alerts are written to the run log and listed in `evals.alerts` in the manifest. They do not block delivery.

- More than 25% of negative (1–2★) reviews in "Other", which suggests `config/themes.yaml` needs updating. Check the distinctive terms in "Other".
- Review volume changes by more than 50% week over week, which may be an incident or an ingestion bug.
- Two or more top-3 themes change in one week. Confirm this is real (e.g. an outage) rather than a data or taxonomy problem.
- Ingestion was partial.
- Judge scores fall below 3.5 on any rubric (once the judge is in use).

### Periodic human review
- **Monthly:** 2 reviewers score one recent pulse with the §3.1 rubrics, repeat the manual PII audit on 50 random reviews, and read a sample of negative "Other" reviews for issues the taxonomy misses.
- **Quarterly:** Refresh `golden_themes` with 100 recent reviews so it doesn't drift from current issues.
- **Stakeholder signal (planned):** Add a one-line feedback prompt to the email ("Useful? Reply 👍/👎 with a note"), and track the replies by hand.

### Regression rule
Any change to a prompt, model, threshold, taxonomy, or classification logic must:
1. Bump the prompt or taxonomy version.
2. Pass `pulse eval --phase 2` and `pulse eval --phase 3` on the frozen datasets.
3. Show no gate failures and no quality metric drop greater than 0.05 compared with the last recorded report.

Changes to `pulse/web/` or `frontend/` must pass `tests/test_web.py` and the frontend build, and be checked in the browser.

---

## 6. Tooling and Reports

```
evals/
├── data/                      # frozen, versioned datasets (§2)
├── human_ratings/             # rubric score sheets per round
├── judge/
│   └── rubric_judge.v1.md     # LLM-as-judge prompt
└── reports/<YYYY-MM-DD>-phase<N>.md
```

- `pulse eval --phase <0-4>` runs the automated metrics for that phase and writes `evals/reports/<date>-phase<N>.md`. The checks live in `pulse/evaluation.py` and `pulse/evaluation_phase<N>.py`. Phases 5 and 6 are not implemented yet.
- `pulse eval --phase 3 --runs 10` adds live LLM runs on `play_snapshot`. Without `--runs`, Phase 3 evaluation stays offline and the live pass-rate gate remains open.
- `pulse eval --all` (planned) runs every phase's automated checks before releases.
- `pulse eval --judge-calibrate` (planned) compares judge scores with the latest human ratings and reports agreement.
- Phases 5A and 5B are evaluated with `tests/test_web.py`, the CI frontend build, and the manual checks above.
- CI runs lint, tests, and the frontend build. Evaluations that need the local datasets run on a developer machine.

### Report template

```markdown
# Eval report — Phase <N> — <date>
Code version: <git sha> · Taxonomy: v1 · Embedding model: <model> · Prompts: actions v2, … · LLM: <model> · Dataset versions: …

## Gates
| Metric | Result | Threshold | Pass |
|---|---|---|---|

## Quality metrics
| Metric | Result | Target | Min | Status |
|---|---|---|---|---|

## Human review (if applicable)
Reviewers: … · Rubric averages: …

## Findings and follow-ups
- …

## Decision
Phase <N> closed: yes / no (reason)
```

---

## 7. Phase Exit Summary

| Phase | Gates that must pass to close | Key quality targets |
|---|---|---|
| 0 | Config rejection, `run_id` correctness, no identity columns, doctor accuracy | — |
| 1 | Coverage ≥ 8 weeks, field validity, 0 duplicates, idempotency, 0 identity fields, PII recall ≥ 98%, manual audit ≤ 1 miss, length/emoji/English filters | PII precision ≥ 95%, language accuracy ≥ 90%, Hinglish discarded ≥ 85% |
| 2 | ≤ 7 themes, full assignment, top-3 precision ≥ 80%, top-3 stability, no LLM calls | Macro-F1 ≥ 0.75, negative "Other" ≤ 20%, rubric averages ≥ 4.0 |
| 3 | 3/3/3, ≤ 250 words, verbatim 100%, 0 PII, numbers match, PII masked in LLM input, validator defect recall 100%, final pass ≥ 95% | First-attempt pass ≥ 80%, quote and action rubrics ≥ 4.0 |
| 4 | Doc fidelity, email correctness, unknown outcomes blocked, idempotency, MCP-only, 0 secrets, partial-failure safety | Delivery < 60 s |
| 5 | Backfill and scheduled GitHub Actions runs, shared state, failure matrix, 0 PII in logs, retention, coverage ≥ 80%, acceptance checklist | Runtime < 15 min, cost within budget |
| 5A | Data fidelity, no review keys, secrets, or PII in responses, request filtering, one writer, jobs never deliver, delivery parity, shared state, build, main flows | Responsive layout, accessibility, readability |
| 5B | Read-only, data fidelity, hidden details, fail-closed startup, state freshness, health check, image hygiene | Memory < 400 MB, page load < 3 s |
| 6 | Phase 1 gates on iOS, store attribution, no regression | iOS macro-F1 within 0.05 of Play Store |

---

## 8. Current Status

As of 28 Dec 2026, from the reports in `evals/reports/`.

| Phase | Automated result | Still open |
|---|---|---|
| 0 | All gates passed | — |
| 1 | All automated gates passed; PII recall and precision 100%, language accuracy 99% | Manual PII audit |
| 2 | All automated gates passed; macro-F1 0.84, negative "Other" 12.5% | Second labeler, 30-per-theme precision sample, human rubrics |
| 3 | Defect recall 25/25, false rejects 0/15 | Live pass-rate runs (`pulse eval --phase 3 --runs 10`) on the v2 prompts, and human rubrics |
| 4 | All gates passed; `2026-W52` delivered and reviewed | — |
| 5 | Pipeline and state tests pass; one manual Actions run restored and saved state | `pulse eval --phase 5`, backfill, two scheduled deliveries, acceptance checklist |
| 5A | `tests/test_web.py` and the frontend build pass in CI | Recorded browser walkthrough |
| 5B | `tests/test_hosted.py` and the Docker image check pass in CI; the smoke test on Render passed on 28 Dec 2026 | Next scheduled run visible in the hosted app, and a memory reading from Render |
| 6 | Not started | — |
