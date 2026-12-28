export type RunStatus = 'running' | 'validated' | 'delivered' | 'failed';
export type StepState = 'done' | 'pending' | 'unknown';
export type StageName = 'ingest' | 'analyze' | 'compose' | 'deliver';
export type StageState = 'done' | 'pending' | 'failed';

export interface Delivery {
  doc: StepState;
  email: StepState;
  pending_step: 'append_doc' | 'send_email' | 'agent' | null;
  doc_url: string | null;
  doc_label: string;
  recipient: string | null;
  subject: string;
  mode: 'mcp_client' | 'agent';
}

export interface Theme {
  id: string;
  label: string;
  description: string;
  rank: number;
  reviews: number;
  share: number;
  avg_rating: number | null;
  negative: number;
  delta: number | null;
}

export interface RunSummary {
  run_id: string;
  week_label: string;
  week_start: string;
  week_end: string;
  window_start: string;
  window_end: string;
  weeks: number;
  status: RunStatus;
  reviews: number;
  has_note: boolean;
  top_themes: Theme[];
  delivery: Delivery;
}

export interface Scheduler {
  name: string;
  url: string | null;
}

export interface RunList {
  current: string;
  schedule: string;
  scheduler: Scheduler | null;
  runs: RunSummary[];
  read_only?: boolean;
}

export interface Note {
  week_label: string;
  themes: { id: string | null; label: string; share_pct: number; trend: 'up' | 'down' | 'flat' | null; one_liner: string }[];
  quotes: { text: string; source: string; rating: number }[];
  actions: { title: string; detail: string; theme_label: string; theme_id: string | null }[];
  markdown: string;
}

export interface Validation {
  passed: boolean;
  word_count: number | null;
  max_words: number;
  checks: { name: string; passed: boolean; detail: string }[];
  error: string | null;
}

export interface RunDetail extends RunSummary {
  min_words: number;
  max_themes: number;
  stats: {
    reviews: number;
    avg_rating: number | null;
    weeks: number;
    themes: number;
    negative: number;
    neutral: number;
    positive: number;
  };
  note: Note | null;
  validation: Validation | null;
  failure: string | null;
}

export interface ThemesView extends RunSummary {
  themes: (Theme & { in_pulse: boolean })[];
  other: number;
  other_terms: string[];
}

export interface ThemeDetail extends Theme {
  focus: string | null;
  volume: { week: string; count: number }[];
  samples: { text: string; source: string; rating: number; date: string; app_version: string | null }[];
}

export interface Trends {
  run_id: string;
  start: string;
  end: string;
  weeks: string[];
  series: { id: string; label: string; shares: number[] }[];
}

export interface Job {
  run_id: string;
  stages: StageName[];
  state: 'running' | 'done' | 'failed';
  stage: StageName | null;
  completed: StageName[];
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface PipelineView {
  run_id: string;
  exists: boolean;
  status: RunStatus | null;
  failure: string | null;
  failure_stage?: StageName | null;
  stages: Record<StageName, StageState>;
  ingest: { stored: number; weeks: number; duplicates: number | null; pii_flagged: number; source_status: string | null };
  analyze: { taxonomy: string | null; classified: number | null; themes: number | null; other: number | null };
  compose: { attempts: number | null; max_attempts: number; tokens: number | null; passed: number | null; checks: number | null };
  delivery: Delivery | null;
  next_stage: StageName | null;
  job: Job | null;
}

export interface DryRun {
  run_id: string;
  remaining: StageName[];
  calls: { operation: string; server: string; tool: string; arguments: Record<string, unknown> }[];
  skipped: string[];
  error: string | null;
}

export interface HealthCheck {
  name: string;
  ok: boolean;
  detail: string;
}

export interface Settings {
  sources: string[];
  min_words: number;
  weeks: number;
  schedule: string;
  scheduler: Scheduler | null;
  recipient: string | null;
  doc_url: string | null;
  doc_label: string;
  mode: 'mcp_client' | 'agent';
  retention_weeks: number;
  import_columns: string[];
}

export interface ImportResult {
  fetched: number;
  inserted: number;
  updated: number;
  unchanged: number;
  duplicates: number;
  too_short: number;
  other_language: number;
  skipped: number;
}

let readOnly: boolean | null = null;

export function setReadOnly(value: boolean) {
  readOnly = value;
}

function unreachable() {
  const local = readOnly === null ? ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname) : !readOnly;
  return local
    ? 'Could not reach the Pulse server. Check that `pulse serve` is running.'
    : 'Could not reach Groww Weekly Pulse. Check your connection and try again in a moment.';
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, init);
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new Error(unreachable());
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(body?.error ?? `The server returned an error (${response.status}).`);
  }
  return body as T;
}

function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method,
    headers: { 'x-pulse-client': '1', 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const api = {
  get: <T>(path: string, signal?: AbortSignal) => request<T>(path, { signal }),
  deliver: (runId: string) =>
    send<{ delivered: boolean; agent_request: boolean }>('POST', `/runs/${runId}/deliver`),
  resolve: (runId: string, resolution: 'done' | 'retry' | 'doc-only') =>
    send<{ status: RunStatus }>('POST', `/runs/${runId}/resolve`, { resolution }),
  startJob: (mode: 'run' | 'resume', runId?: string) =>
    send<Job>('POST', '/jobs', { mode, run_id: runId }),
  saveWeeks: (weeks: number) => send<Settings>('PUT', '/settings', { weeks }),
  syncState: () => send<{ snapshot: string }>('POST', '/state/pull'),
  importFile: (file: File) =>
    request<ImportResult>(`/import?filename=${encodeURIComponent(file.name)}`, {
      method: 'POST',
      headers: { 'x-pulse-client': '1', 'content-type': 'application/octet-stream' },
      body: file,
    }),
};
