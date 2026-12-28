import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useSearchParams } from 'react-router';
import { api, setReadOnly, type Job, type RunList } from './api';
import { errorMessage } from './format';

interface PulseContext {
  list: RunList | null;
  error: string | null;
  readOnly: boolean;
  runId: string | null;
  selectRun: (id: string) => void;
  link: (path: string, extra?: Record<string, string>) => string;
  version: number;
  refresh: () => void;
  job: Job | null;
  setJob: (job: Job | null) => void;
}

const Ctx = createContext<PulseContext | null>(null);

export function usePulse() {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error('usePulse must be used inside PulseProvider');
  return ctx;
}

export function PulseProvider({ children }: { children: ReactNode }) {
  const [params, setParams] = useSearchParams();
  const [list, setList] = useState<RunList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [job, setJob] = useState<Job | null>(null);

  const refresh = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    const ctrl = new AbortController();
    api
      .get<RunList>('/runs', ctrl.signal)
      .then((data) => {
        setReadOnly(Boolean(data.read_only));
        setList(data);
        setError(null);
      })
      .catch((err) => !ctrl.signal.aborted && setError(errorMessage(err)));
    return () => ctrl.abort();
  }, [version]);

  const readOnly = Boolean(list?.read_only);
  const writable = list !== null && !readOnly;
  useEffect(() => {
    if (!writable) return;
    api.get<{ job: Job | null }>('/jobs').then((d) => setJob(d.job)).catch(() => undefined);
  }, [writable]);

  const running = job?.state === 'running';
  const stage = job?.stage;
  useEffect(() => {
    if (!running || readOnly) return;
    const timer = window.setInterval(async () => {
      try {
        const { job: next } = await api.get<{ job: Job | null }>('/jobs');
        setJob(next);
        if (!next || next.stage !== stage || next.state !== 'running') refresh();
      } catch {
        /* keep polling through transient failures */
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [running, stage, refresh, readOnly]);

  const requested = params.get('run');
  const runId = useMemo(() => {
    if (!list) return null;
    if (requested && (requested === list.current || list.runs.some((r) => r.run_id === requested))) {
      return requested;
    }
    return list.runs[0]?.run_id ?? null;
  }, [list, requested]);

  const selectRun = useCallback(
    (id: string) => setParams({ run: id }),
    [setParams],
  );

  const link = useCallback(
    (path: string, extra: Record<string, string> = {}) => {
      const query = new URLSearchParams({ ...(runId ? { run: runId } : {}), ...extra }).toString();
      return query ? `${path}?${query}` : path;
    },
    [runId],
  );

  const value = { list, error, readOnly, runId, selectRun, link, version, refresh, job, setJob };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/** The selected run if it exists, otherwise the most recent stored run. */
export function useStoredRun() {
  const { list, runId } = usePulse();
  return list?.runs.find((r) => r.run_id === runId) ?? list?.runs[0] ?? null;
}

export function useApi<T>(path: string | null) {
  const { version } = usePulse();
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({
    path: null,
    data: null,
    error: null,
  });

  useEffect(() => {
    if (!path) return;
    const ctrl = new AbortController();
    api
      .get<T>(path, ctrl.signal)
      .then((data) => setState({ path, data, error: null }))
      .catch((err) => {
        if (!ctrl.signal.aborted) setState({ path, data: null, error: errorMessage(err) });
      });
    return () => ctrl.abort();
  }, [path, version]);

  const current = state.path === path;
  return {
    data: current ? state.data : null,
    error: current ? state.error : null,
    loading: Boolean(path) && !current,
  };
}
