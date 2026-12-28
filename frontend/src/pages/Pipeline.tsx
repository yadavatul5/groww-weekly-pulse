import { useEffect, useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { api, type DryRun, type HealthCheck, type PipelineView, type RunDetail, type StageName } from '../api';
import { DeliverModal, PendingDelivery } from '../components/DeliverModal';
import type { IconName } from '../components/icons';
import { Badge, Banner, Button, cx, ErrorState, Loading, Modal, Page, PageHeader, Section, StepBadge, WeekSelect } from '../components/ui';
import { capitalize, count, errorMessage } from '../format';
import { useApi, usePulse } from '../state';

const STAGES: StageName[] = ['ingest', 'analyze', 'compose', 'deliver'];
type Shown = 'done' | 'pending' | 'failed' | 'running';

export function Pipeline() {
  const { list, readOnly, runId, job, setJob, selectRun } = usePulse();
  const current = list!.current;
  const id = runId ?? current;
  const { data, error } = useApi<PipelineView>(`/runs/${id}/pipeline`);
  const [confirm, setConfirm] = useState<'run' | 'resume' | null>(null);
  const [dry, setDry] = useState(false);
  const [delivering, setDelivering] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const busy = job?.state === 'running';
  const currentRun = list!.runs.find((r) => r.run_id === current);
  const currentLocked = currentRun ? currentRun.delivery.doc !== 'pending' || currentRun.delivery.email !== 'pending' : false;
  const next = data?.next_stage ?? null;

  async function start(mode: 'run' | 'resume') {
    setConfirm(null);
    setActionError(null);
    try {
      const started = await api.startJob(mode, id);
      setJob(started);
      selectRun(started.run_id);
    } catch (err) {
      setActionError(errorMessage(err));
    }
  }

  function resume() {
    if (next === 'deliver') setDelivering(true);
    else setConfirm('resume');
  }

  return (
    <Page title="Pipeline">
      <PageHeader
        title="Pipeline"
        meta={<WeekSelect includeCurrent />}
        subtitle={`Run ${id} · Ingestion, theme classification, note composition, and delivery`}
        actions={!readOnly && (
          <>
            <Button onClick={() => setDry(true)} disabled={!data}>Dry run</Button>
            <Button onClick={resume} disabled={busy || !next || Boolean(data?.delivery?.pending_step)}>Resume</Button>
            <Button
              variant="primary"
              icon="play_arrow"
              disabled={busy || currentLocked}
              title={currentLocked ? `${current} has already been delivered` : `Start ${current}`}
              onClick={() => setConfirm('run')}
            >
              Run {current}
            </Button>
          </>
        )}
      />

      {actionError && <Banner tone="error" title="Could not start the pipeline">{actionError}</Banner>}
      {job?.state === 'running' && (
        <Banner tone="warning" title={`Running ${job.run_id}`}>
          {capitalize(job.stage ?? '')} in progress. You can leave this page while it runs.
        </Banner>
      )}
      {job?.state === 'done' && job.run_id === id && (
        <Banner tone="success" title={`${id} is ready`}>
          The note was composed and validated. <Link to={`/?run=${id}`} className="underline">Review it</Link> before delivering.
        </Banner>
      )}
      {job?.state === 'failed' && job.run_id === id && (
        <Banner tone="error" title={`${capitalize(job.stage ?? 'Pipeline')} failed for ${id}`}>{job.error}</Banner>
      )}

      {error ? <ErrorState message={error} /> : !data ? <Loading /> : (
        <>
          {data.failure && !(job?.state === 'failed' && job.run_id === id) && (
            <Banner tone="error" title={`${capitalize(data.failure_stage ?? 'compose')} failed for ${id}`}>{data.failure}</Banner>
          )}
          {data.delivery && !readOnly && <PendingDelivery runId={id} delivery={data.delivery} />}
          <Stages view={data} />
        </>
      )}
      {!readOnly && <Health />}

      {confirm && (
        <Modal
          title={confirm === 'run' ? `Run ${current}?` : `Resume ${id}?`}
          onClose={() => setConfirm(null)}
          footer={
            <>
              <Button onClick={() => setConfirm(null)}>Cancel</Button>
              <Button variant="primary" icon="play_arrow" onClick={() => start(confirm)}>{confirm === 'run' ? 'Start run' : 'Resume'}</Button>
            </>
          }
        >
          <p className="text-body-md text-on-surface-variant">
            {confirm === 'run'
              ? `This fetches the latest reviews, classifies them, and composes a note for ${current}.`
              : `This continues from ${capitalize(next ?? '')} through composing the note.`}{' '}
            Composition uses LLM tokens. Nothing is delivered until you confirm it.
          </p>
          {confirm === 'run' && currentRun?.has_note && (
            <Banner tone="warning">The existing note for {current} will be replaced.</Banner>
          )}
        </Modal>
      )}
      {dry && <DryRunModal runId={id} onClose={() => setDry(false)} />}
      {delivering && <DeliverFromPipeline runId={id} onClose={() => setDelivering(false)} />}
    </Page>
  );
}

function DeliverFromPipeline({ runId, onClose }: { runId: string; onClose: () => void }) {
  const { data, error } = useApi<RunDetail>(`/runs/${runId}`);
  if (data) return <DeliverModal run={data} onClose={onClose} />;
  return (
    <Modal title="Deliver weekly pulse" onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      {error ? <Banner tone="error">{error}</Banner> : <p className="text-body-md text-on-surface-muted">Loading…</p>}
    </Modal>
  );
}

function Stages({ view }: { view: PipelineView }) {
  const { job } = usePulse();
  const mine = job?.run_id === view.run_id ? job : null;

  function shown(stage: StageName): Shown {
    if (mine?.state === 'running') {
      if (mine.completed.includes(stage)) return 'done';
      if (mine.stage === stage) return 'running';
      if (mine.stages.includes(stage) || stage === 'deliver') return 'pending';
    }
    if (mine?.state === 'failed' && mine.stage === stage) return 'failed';
    return view.stages[stage];
  }

  const label = (stage: StageName, s: Shown) => {
    if (s === 'running') return 'Running…';
    if (s === 'failed') return stage === 'deliver' ? 'Needs review' : 'Failed';
    if (s === 'pending') return 'Pending';
    return stage === 'compose' ? 'Validated' : stage === 'deliver' ? 'Delivered' : 'Completed';
  };
  const style: Record<Shown, [string, string, string]> = {
    done: ['bg-groww-green-tint/50 border-groww-green/30', 'bg-primary text-on-primary', 'text-primary'],
    running: ['bg-warning-container/60 border-warning/30', 'bg-warning text-on-primary', 'text-warning'],
    failed: ['bg-error-container/60 border-error/30', 'bg-error text-on-error', 'text-error'],
    pending: ['bg-surface-container-low border-outline-variant', 'bg-surface-container text-on-surface-variant border border-outline-variant', 'text-on-surface-muted'],
  };

  const { ingest, analyze, compose, delivery } = view;
  const ingestStatus = ingest.source_status ?? (view.exists ? 'ok' : null);
  return (
    <>
      <Section id="stages-heading" tone="feature" title="Pipeline stages" description={`${STAGES.filter((s) => shown(s) === 'done').length} of ${STAGES.length} stages complete`} icon="account_tree">
        <ol className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          {STAGES.map((stage, i) => {
            const s = shown(stage);
            const [box, dot, text] = style[s];
            return (
              <li key={stage} className={cx('flex items-center gap-3 p-3 rounded-sm border', box)}>
                <span className={cx('w-7 h-7 rounded-full flex items-center justify-center font-mono text-mono-sm shrink-0', dot)}>{i + 1}</span>
                <div>
                  <div className="font-headline text-title-md">{capitalize(stage)}</div>
                  <div className={cx('font-label text-label-sm', text)}>{label(stage, s)}</div>
                </div>
              </li>
            );
          })}
        </ol>
      </Section>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <StageCard id="ingest" icon="database" title="1. Ingest" aside={ingestStatus && <Badge tone={ingestStatus === 'ok' ? 'success' : 'warning'}>{ingestStatus === 'ok' ? 'OK' : capitalize(ingestStatus)}</Badge>}>
          <dl className="grid grid-cols-2 gap-4 tabular-nums">
            <Metric label="Stored reviews" tone="text-primary">{count(ingest.stored)}</Metric>
            <Metric label="Window">{ingest.weeks} weeks</Metric>
            <Metric label="Duplicates" title={ingest.duplicates == null ? 'Not recorded for this run' : undefined}>{count(ingest.duplicates)}</Metric>
            <Metric label="PII-flagged" tone={ingest.pii_flagged ? 'text-error' : undefined}>{count(ingest.pii_flagged)}</Metric>
          </dl>
        </StageCard>
        <StageCard id="analyze" icon="category" title="2. Analyze" aside={analyze.taxonomy && <Mono>taxonomy {analyze.taxonomy}</Mono>}>
          <dl className="grid grid-cols-3 gap-4 tabular-nums">
            <Metric label="Classified">{count(analyze.classified)}</Metric>
            <Metric label="Themes kept">{count(analyze.themes)}</Metric>
            <Metric label="Other count">{count(analyze.other)}</Metric>
          </dl>
        </StageCard>
        <StageCard id="compose" icon="edit_note" title="3. Compose" aside={compose.attempts != null && <Mono>Attempt {compose.attempts} of {compose.max_attempts}</Mono>}>
          <dl className="grid grid-cols-2 gap-4 tabular-nums">
            <div>
              <dt className="text-label-sm text-on-surface-muted">Validation</dt>
              <dd className={cx('font-body text-body-md font-medium', compose.checks == null ? 'text-on-surface-muted' : compose.passed === compose.checks ? 'text-primary' : 'text-error')}>
                {compose.checks == null ? 'Not run' : compose.passed === compose.checks ? `All ${compose.checks} checks passed` : `${compose.passed} of ${compose.checks} checks passed`}
              </dd>
            </div>
            <div>
              <dt className="text-label-sm text-on-surface-muted">LLM token usage</dt>
              <dd className="font-mono text-mono-sm pt-1">{compose.tokens == null ? '—' : `${count(compose.tokens)} tokens`}</dd>
            </div>
          </dl>
        </StageCard>
        <StageCard id="deliver" icon="send" title="4. Deliver">
          <div className="flex flex-col gap-3 text-body-md">
            <div className="flex items-center justify-between"><span>Google Doc append</span><StepBadge state={delivery?.doc ?? 'pending'} /></div>
            <div className="flex items-center justify-between"><span>Email send</span><StepBadge state={delivery?.email ?? 'pending'} /></div>
          </div>
        </StageCard>
      </div>
    </>
  );
}

function StageCard({ id, icon, title, aside, children }: { id: string; icon: IconName; title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <Section as="article" id={`stage-${id}`} icon={icon} title={title} aside={aside}>
      {children}
    </Section>
  );
}

const Mono = ({ children }: { children: ReactNode }) => <span className="font-mono text-mono-sm text-on-surface-variant">{children}</span>;

function Metric({ label, children, tone = 'text-on-surface', title }: { label: string; children: ReactNode; tone?: string; title?: string }) {
  return (
    <div title={title}>
      <dt className="text-label-sm text-on-surface-muted">{label}</dt>
      <dd className={cx('font-headline text-headline-md', tone)}>{children}</dd>
    </div>
  );
}

const HEALTH: [string, string][] = [['config', 'Config'], ['database', 'Database'], ['llm', 'LLM key'], ['delivery', 'Delivery server']];

function Health() {
  const [checks, setChecks] = useState<Record<string, HealthCheck>>({});
  const [round, setRound] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    const put = (list: HealthCheck[]) => setChecks((c) => ({ ...c, ...Object.fromEntries(list.map((x) => [x.name, x])) }));
    const fail = (names: string[]) => (err: unknown) => {
      if (!ctrl.signal.aborted) put(names.map((name) => ({ name, ok: false, detail: errorMessage(err) })));
    };
    api.get<{ checks: HealthCheck[] }>('/health', ctrl.signal).then((d) => put(d.checks), fail(['config', 'database', 'llm']));
    api.get<HealthCheck>('/health/delivery', ctrl.signal).then((d) => put([d]), fail(['delivery']));
    return () => ctrl.abort();
  }, [round]);

  const failures = HEALTH.map(([k]) => checks[k]).filter((c) => c && !c.ok);
  const pending = HEALTH.some(([k]) => !checks[k]);
  return (
    <Section
      id="health-heading"
      title="System health check"
      icon="fact_check"
      aside={
        <button type="button" disabled={pending} onClick={() => { setChecks({}); setRound((r) => r + 1); }} className="text-primary hover:underline font-label text-label-md disabled:text-on-surface-muted disabled:no-underline">
          Check again
        </button>
      }
    >
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        {HEALTH.map(([key, label]) => {
          const c = checks[key];
          return (
            <div key={key} title={c?.detail} className="p-3.5 rounded-sm bg-surface-container-low border border-outline-variant flex items-center justify-between gap-2">
              <span className="font-label text-label-lg">{label}</span>
              {!c ? <Badge tone="neutral">Checking</Badge> : c.ok ? <Badge tone="success">OK</Badge> : <Badge tone="error">{key === 'delivery' ? 'Blocked' : 'Failed'}</Badge>}
            </div>
          );
        })}
      </div>
      {failures.map((c) => <p key={c.name} className="text-body-sm text-error whitespace-pre-line break-words">{c.detail}</p>)}
    </Section>
  );
}

function DryRunModal({ runId, onClose }: { runId: string; onClose: () => void }) {
  const { data, error } = useApi<DryRun>(`/runs/${runId}/dry-run`);
  return (
    <Modal wide title={`Dry run for ${runId}`} subtitle="Nothing was changed or sent." onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      {error ? <Banner tone="error">{error}</Banner> : !data ? <p className="text-body-md text-on-surface-muted">Loading…</p> : (
        <>
          <p className="text-body-md">
            {data.remaining.length ? `Remaining stages: ${data.remaining.map(capitalize).join(' → ')}.` : 'Every stage is complete for this run.'}
          </p>
          {data.error && <Banner tone="error" title="Delivery is blocked">{data.error}</Banner>}
          {data.skipped.length > 0 && (
            <p className="text-body-sm text-on-surface-variant">Already done and skipped: {data.skipped.join(', ')}.</p>
          )}
          {data.calls.length > 0 ? (
            <>
              <p className="text-body-sm text-on-surface-variant">{data.calls.length} MCP call(s) would be made on delivery:</p>
              <pre className="bg-surface-container-low border border-outline-variant rounded-sm p-4 font-mono text-mono-sm whitespace-pre-wrap break-words max-h-80 overflow-y-auto">
                {JSON.stringify(data.calls, null, 2)}
              </pre>
            </>
          ) : !data.error && (
            <p className="text-body-sm text-on-surface-variant">
              {data.remaining.includes('compose') ? 'Delivery calls can be previewed once the note is composed.' : 'No delivery calls are left to make.'}
            </p>
          )}
        </>
      )}
    </Modal>
  );
}
