import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import type { Note, RunDetail, Validation } from '../api';
import { canDeliver, DeliverModal, PendingDelivery } from '../components/DeliverModal';
import {
  Bar, buttonClass, Button, cx, Empty, ErrorState, ExternalButton, focusRing, Icon, Loading, Modal, Page,
  PageHeader, Section, StatusBadge, StepBadge, WeekSelect,
} from '../components/ui';
import { capitalize, count, dateRange } from '../format';
import { useApi, usePulse, useStoredRun } from '../state';

export function NoRuns() {
  const { list, readOnly } = usePulse();
  return (
    <Page title="Weekly Pulse">
      <PageHeader title="Weekly Pulse" />
      <Empty title="No weekly runs yet">
        {readOnly ? (
          <p>The first weekly note will appear here after the next scheduled run ({list?.schedule}).</p>
        ) : (
          <>
            <p>Start a run from the Pipeline page to ingest reviews and compose the first note.</p>
            <Link to="/pipeline" className={cx(buttonClass('primary'), 'mt-4')}>Go to Pipeline</Link>
          </>
        )}
      </Empty>
    </Page>
  );
}

export function WeeklyPulse() {
  const stored = useStoredRun();
  const { data, error } = useApi<RunDetail>(stored ? `/runs/${stored.run_id}` : null);
  if (!stored) return <NoRuns />;
  if (!data) {
    return (
      <Page title="Weekly Pulse">
        <PageHeader title={stored.week_label} meta={<WeekSelect />} />
        {error ? <ErrorState message={error} /> : <Loading />}
      </Page>
    );
  }
  return <PulseView key={data.run_id} run={data} />;
}

async function copyText(text: string) {
  const onCopy = (e: ClipboardEvent) => {
    e.clipboardData?.setData('text/plain', text);
    e.preventDefault();
  };
  document.addEventListener('copy', onCopy);
  const copied = document.execCommand('copy');
  document.removeEventListener('copy', onCopy);
  if (copied) return true;
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

function PulseView({ run }: { run: RunDetail }) {
  const { link, readOnly } = usePulse();
  const [delivering, setDelivering] = useState(false);
  const [copied, setCopied] = useState(false);
  const [manualCopy, setManualCopy] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const t = window.setTimeout(() => setCopied(false), 1800);
    return () => window.clearTimeout(t);
  }, [copied]);

  async function copy() {
    if (await copyText(run.note!.markdown)) setCopied(true);
    else setManualCopy(true);
  }

  const delivered = run.status === 'delivered';
  return (
    <Page title="Weekly Pulse">
      <PageHeader
        title={run.week_label}
        meta={<><WeekSelect /><StatusBadge status={run.status} large /></>}
        subtitle={`Reviews analysed: ${dateRange(run.window_start, run.window_end)} · ${count(run.reviews)} English Play Store reviews, ${run.min_words}+ words`}
        actions={
          <>
            <Button icon={copied ? 'check' : 'content_copy'} onClick={copy} disabled={!run.note}>
              <span aria-live="polite">{copied ? 'Copied' : 'Copy note'}</span>
            </Button>
            {run.delivery.doc_url && <ExternalButton href={run.delivery.doc_url}>Open Google Doc</ExternalButton>}
            {!readOnly && (
              <Button variant="primary" icon={delivered ? 'check' : 'send'} disabled={!canDeliver(run)} onClick={() => setDelivering(true)}>
                {delivered ? 'Delivered' : 'Deliver pulse'}
              </Button>
            )}
          </>
        }
      />
      {!readOnly && <PendingDelivery runId={run.run_id} delivery={run.delivery} />}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-8 items-start">
        <div className="xl:col-span-8 flex flex-col gap-6 min-w-0">
          {run.note ? (
            <NoteDocument note={run.note} runId={run.run_id} />
          ) : (
            <Empty title={run.status === 'failed' ? 'This week’s run failed' : 'No note composed yet'}>
              <p>{run.failure ?? (readOnly ? 'The note for this week has not been composed yet.' : 'Compose the note from the Pipeline page.')}</p>
              <Link to={link('/pipeline', { run: run.run_id })} className={cx(buttonClass('secondary'), 'mt-4')}>Open Pipeline</Link>
            </Empty>
          )}
        </div>
        <aside aria-label="Run details" className="xl:col-span-4 grid grid-cols-1 md:grid-cols-2 xl:flex xl:flex-col items-start xl:items-stretch gap-4 min-w-0">
          <SummaryStats stats={run.stats} />
          {run.validation && <ValidationCard validation={run.validation} maxThemes={run.max_themes} />}
          <Section as="article" tone="rail" id="delivery-status-heading" title="Delivery" icon="send" className="gap-3 text-body-md">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2"><Icon name="description" className="text-body-lg text-on-surface-muted" />Append to Google Doc</span>
              <StepBadge state={run.delivery.doc} />
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2"><Icon name="mail" className="text-body-lg text-on-surface-muted" />Send email</span>
              <StepBadge state={run.delivery.email} />
            </div>
          </Section>
        </aside>
      </div>
      {delivering && !readOnly && <DeliverModal run={run} onClose={() => setDelivering(false)} />}
      {manualCopy && run.note && (
        <Modal
          wide
          title="Copy note"
          subtitle="The browser blocked clipboard access. Copy the text below."
          onClose={() => setManualCopy(false)}
          footer={<Button onClick={() => setManualCopy(false)}>Close</Button>}
        >
          <textarea
            readOnly
            aria-label="Note text"
            value={run.note.markdown}
            onFocus={(e) => e.currentTarget.select()}
            className="w-full h-80 rounded-sm border-outline-variant bg-surface-container-low font-mono text-mono-sm"
          />
        </Modal>
      )}
    </Page>
  );
}

const TREND = { up: 'trending_up', down: 'trending_down', flat: 'trending_flat' } as const;

const ratingTone = (rating: number) => (rating <= 2 ? 'text-error' : rating === 3 ? 'text-warning' : 'text-primary');

function NoteDocument({ note, runId }: { note: Note; runId: string }) {
  const { link } = usePulse();
  const themeLink = (id: string) => link('/themes', { run: runId, theme: id });
  return (
    <div className="flex flex-col gap-10">
      <Section
        id="top-themes-heading"
        tone="feature"
        icon="leaderboard"
        eyebrow="01 / What matters"
        title="Top themes"
        description="The highest-ranked themes and their share of reviews"
        bare
      >
        <ol className="grid grid-cols-1 sm:grid-cols-3 md:grid-cols-1 lg:grid-cols-3 gap-1.5">
          {note.themes.map((t, i) => (
            <li key={t.label} className="relative bg-surface border border-outline-variant rounded-lg p-4 md:p-5 flex flex-col gap-3 lg:gap-5 hover:border-outline transition-colors duration-state-change">
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-mono-sm text-on-surface-muted tabular-nums">#{String(i + 1).padStart(2, '0')}</span>
                {t.id && <Icon name="chevron_right" className="text-headline-md text-on-surface-muted" />}
              </div>
              <div className="flex-1">
                <h3 className="font-headline text-headline-sm text-pretty">
                  {t.id ? (
                    <Link to={themeLink(t.id)} className={cx('text-on-surface hover:text-primary rounded-sm after:absolute after:inset-0 after:rounded-lg transition-colors duration-state-change', focusRing)}>
                      {t.label}
                    </Link>
                  ) : t.label}
                </h3>
                <p className="font-body text-body-md text-on-surface-variant mt-1.5 text-pretty">{capitalize(t.one_liner)}</p>
              </div>
              <div className="flex flex-col gap-2.5 tabular-nums">
                <div className="flex items-baseline gap-2">
                  <span className="font-headline text-headline-lg">{t.share_pct}%</span>
                  <span className="font-label text-label-sm text-on-surface-muted">of reviews</span>
                  {t.trend && (
                    <span className="ml-auto" title={`Share ${t.trend} since last week`}>
                      <Icon name={TREND[t.trend]} className="text-body-lg text-on-surface-muted" />
                      <span className="sr-only">Share {t.trend} since last week</span>
                    </span>
                  )}
                </div>
                <Bar className="w-full h-1" value={t.share_pct} color="bg-primary" />
              </div>
            </li>
          ))}
        </ol>
      </Section>

      <Section
        id="what-users-said-heading"
        tone="open"
        icon="forum"
        eyebrow="02 / In their words"
        title="What users said"
        description="Verbatim excerpts from this period's reviews"
        className="gap-3"
      >
        {note.quotes.map((q, i) => (
          <blockquote key={i} className="bg-surface border border-tray-line rounded-lg shadow-card overflow-hidden flex flex-col">
            <p className="px-5 py-5 md:px-6 font-body text-body-xl text-on-surface text-pretty break-words">“{q.text}”</p>
            <footer className="px-5 md:px-6 py-2.5 bg-surface-header border-t border-outline-variant flex flex-wrap items-center gap-x-3 gap-y-1 tabular-nums">
              <span className={cx('font-label text-label-md tracking-wider', ratingTone(q.rating))} role="img" aria-label={`${q.rating} out of 5 stars`}>
                <span aria-hidden="true">{'★'.repeat(q.rating)}<span className="text-outline">{'★'.repeat(Math.max(0, 5 - q.rating))}</span></span>
              </span>
              <span className="font-label text-label-md text-on-surface-variant">{q.source}</span>
              <span className="ml-auto font-mono text-eyebrow uppercase text-on-surface-muted">Verbatim</span>
            </footer>
          </blockquote>
        ))}
      </Section>

      <Section
        id="three-actions-heading"
        tone="accent"
        icon="task_alt"
        eyebrow="03 / What to do next"
        title="Three actions"
        description="Recommended steps for the top themes"
        flush
      >
        <ol className="p-5 md:p-6 flex flex-col">
          {note.actions.map((a, i) => {
            const chip = 'inline-flex w-fit items-center px-2.5 py-0.5 rounded-full bg-tray-mint text-primary font-label text-label-sm';
            const last = i === note.actions.length - 1;
            return (
              <li key={a.title} className="flex gap-4">
                <div className="flex flex-col items-center shrink-0" aria-hidden="true">
                  <span className="w-7 h-7 rounded-full bg-tray-mint border border-tray-mint-line text-primary flex items-center justify-center font-mono text-mono-sm tabular-nums">{i + 1}</span>
                  {!last && <span className="w-px flex-1 bg-tray-mint-line my-1.5" />}
                </div>
                <div className={cx('flex-1 min-w-0 flex flex-col gap-2', !last && 'pb-7')}>
                  <h3 className="font-headline text-headline-sm pt-0.5">{a.title}</h3>
                  <p className="font-body text-body-md text-on-surface-variant text-pretty">{capitalize(a.detail)}</p>
                  {a.theme_id ? (
                    <Link to={themeLink(a.theme_id)} className={cx(chip, 'hover:bg-primary-container transition-colors duration-state-change', focusRing)}>{a.theme_label}</Link>
                  ) : (
                    <span className={chip}>{a.theme_label}</span>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      </Section>
    </div>
  );
}

function SummaryStats({ stats }: { stats: RunDetail['stats'] }) {
  const items = [
    [count(stats.reviews), 'Reviews'],
    [stats.avg_rating == null ? '—' : `${stats.avg_rating.toFixed(1)} ★`, 'Average rating'],
    [`${stats.weeks}-week`, 'Analysis window'],
    [String(stats.themes), 'Themes'],
  ];
  const split = [
    { label: 'Negative 1–2★', value: stats.negative, color: 'bg-error' },
    { label: 'Neutral 3★', value: stats.neutral, color: 'bg-warning' },
    { label: 'Positive 4–5★', value: stats.positive, color: 'bg-groww-green' },
  ];
  const total = split.reduce((s, x) => s + x.value, 0) || 1;
  return (
    <Section as="article" tone="rail" id="summary-stats-heading" title="Summary stats" icon="bar_chart" className="gap-4">
      <div className="grid grid-cols-2 gap-2 tabular-nums">
        {items.map(([value, label]) => (
          <div key={label} className="bg-surface-header rounded-sm px-3 py-2.5">
            <div className="font-label text-label-sm text-on-surface-variant">{label}</div>
            <div className="font-headline text-headline-md">{value}</div>
          </div>
        ))}
      </div>
      <div className="flex flex-col gap-2.5">
        <div className="font-label text-label-md text-on-surface">Rating split</div>
        <div className="w-full h-2.5 rounded-full overflow-hidden flex bg-surface-container" role="img" aria-label={`Rating split: ${stats.negative} negative, ${stats.neutral} neutral, ${stats.positive} positive`}>
          {split.map((s) => <div key={s.label} className={cx('h-full', s.color)} style={{ width: `${(s.value / total) * 100}%` }} />)}
        </div>
        <div className="flex flex-col gap-1.5 pt-1 tabular-nums">
          {split.map((s) => (
            <div key={s.label} className="flex items-center justify-between text-body-sm">
              <span className="flex items-center gap-2 text-on-surface-variant">
                <span className={cx('w-2 h-2 rounded-full', s.color)} aria-hidden="true" />
                {s.label}
              </span>
              <span className="font-label text-label-md">{count(s.value)}</span>
            </div>
          ))}
        </div>
      </div>
    </Section>
  );
}

function ValidationCard({ validation: v, maxThemes }: { validation: Validation; maxThemes: number }) {
  const labels: [string, string][] = [
    ['counts', '3 themes, 3 quotes and 3 actions'],
    ['verbatim_quotes', 'Quotes verbatim'],
    ['no_pii', 'No personal data'],
    ['action_themes', 'Actions match top themes'],
    ['numbers', 'Percentages verified'],
    ['word_count', `Within ${v.max_words} words`],
    ['theme_count', `At most ${maxThemes} themes`],
  ];
  const byName = new Map(v.checks.map((c) => [c.name, c]));
  return (
    <Section
      as="article"
      tone="rail"
      id="validation-heading"
      title="Validation"
      icon="fact_check"
      className="gap-3"
      aside={v.word_count != null && (
        <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums" title="Words">{v.word_count} / {v.max_words}</span>
      )}
    >
      {v.error ? (
        <p className="text-body-sm text-error">{v.error}</p>
      ) : (
        <>
          <Bar
            className="w-full h-2"
            value={((v.word_count ?? 0) / v.max_words) * 100}
            color={(v.word_count ?? 0) > v.max_words ? 'bg-error' : 'bg-groww-green'}
          />
          <ul className="flex flex-col gap-2.5 pt-1">
            {labels.map(([name, label]) => {
              const check = byName.get(name);
              if (!check) return null;
              return (
                <li key={name} className="flex items-start gap-2.5 text-body-sm" title={check.detail}>
                  <Icon name={check.passed ? 'check_circle' : 'cancel'} className={cx('text-body-lg mt-0.5', check.passed ? 'text-primary' : 'text-error')} />
                  <span>
                    <span className="sr-only">{check.passed ? 'Passed: ' : 'Failed: '}</span>
                    {label}
                    {!check.passed && <span className="block text-error">{check.detail}</span>}
                  </span>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </Section>
  );
}
