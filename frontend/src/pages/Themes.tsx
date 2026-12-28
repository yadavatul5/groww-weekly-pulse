import { useState } from 'react';
import { useSearchParams } from 'react-router';
import type { ThemeDetail, ThemesView } from '../api';
import { Bar, cx, Empty, ErrorState, focusRing, Loading, Page, PageHeader, Section, WeekSelect } from '../components/ui';
import { capitalize, count, dateRange, longDate } from '../format';
import { useApi, usePulse, useStoredRun } from '../state';
import { NoRuns } from './WeeklyPulse';

const COLUMNS: [string, boolean][] = [
  ['Rank', false], ['Theme', false], ['Reviews', true], ['Share', false],
  ['Avg rating', true], ['Negative share', false], ['WoW', true],
];

export function Themes() {
  const stored = useStoredRun();
  const { readOnly } = usePulse();
  const { data, error } = useApi<ThemesView>(stored ? `/runs/${stored.run_id}/themes` : null);
  const [params, setParams] = useSearchParams();
  if (!stored) return <NoRuns />;

  const selected = data?.themes.find((t) => t.id === params.get('theme')) ?? data?.themes[0];
  const maxShare = Math.max(1, ...(data?.themes.map((t) => t.share) ?? []));
  const hasDelta = data?.themes.some((t) => t.delta != null);

  return (
    <Page title="Themes">
      <PageHeader
        title="Themes"
        meta={<WeekSelect />}
        subtitle={`${data ? `${data.themes.length} ranked product themes · ` : ''}${count(stored.reviews)} English Play Store reviews (${dateRange(stored.window_start, stored.window_end)})`}
      />
      {error ? <ErrorState message={error} /> : !data ? <Loading /> : !selected ? (
        <Empty title="No themes for this run">{readOnly ? 'No themes have been identified for this week yet.' : 'Run the analysis from the Pipeline page.'}</Empty>
      ) : (
        <>
          <Section id="ranked-themes" title="Ranked themes" description="Select a theme to see its details below." icon="leaderboard" flush>
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse whitespace-nowrap">
                <thead className="border-b border-outline-variant">
                  <tr>
                    {COLUMNS.map(([label, right]) => (
                      <th key={label} scope="col" className={cx('px-3 py-3 first:pl-4 md:first:pl-6 last:pr-4 md:last:pr-6 text-on-surface-muted font-mono text-eyebrow uppercase', right && 'text-right')}>{label}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-outline-variant tabular-nums text-body-md [&_td:first-child]:pl-4 md:[&_td:first-child]:pl-6 [&_td:last-child]:pr-4 md:[&_td:last-child]:pr-6">
                  {data.themes.map((t) => {
                    const active = t.id === selected.id;
                    const choose = () => setParams({ run: data.run_id, theme: t.id }, { replace: true });
                    return (
                      <tr
                        key={t.id}
                        onClick={choose}
                        className={cx('cursor-pointer transition-colors duration-state-change', active ? 'bg-groww-green-tint [&>td:first-child]:shadow-[inset_3px_0_0_#006C4F]' : 'hover:bg-surface-container-low')}
                      >
                        <td className="px-3 py-3.5 text-on-surface-variant font-mono text-mono-sm">{t.rank}</td>
                        <td className="px-3 py-3.5">
                          <div className="flex items-center gap-2">
                            <button type="button" aria-pressed={active} onClick={(e) => { e.stopPropagation(); choose(); }} className={cx('font-headline text-title-md text-on-surface text-left rounded-sm', focusRing)}>
                              {t.label}
                            </button>
                            {t.in_pulse && (
                              <span className="inline-flex w-fit items-center px-2 py-0.5 rounded-full bg-success-container text-on-success-container font-label text-label-sm">In this week's pulse</span>
                            )}
                          </div>
                        </td>
                        <td className="px-3 py-3.5 text-right">{count(t.reviews)}</td>
                        <td className="px-3 py-3.5">
                          <div className="flex items-center gap-2"><span className="w-9">{t.share}%</span><Bar value={(t.share / maxShare) * 100} /></div>
                        </td>
                        <td className="px-3 py-3.5 text-right">{t.avg_rating?.toFixed(1) ?? '—'}</td>
                        <td className="px-3 py-3.5">
                          <div className="flex items-center gap-2">
                            <span className={cx('w-9', t.negative >= 50 ? 'text-error' : 'text-on-surface-variant')}>{t.negative}%</span>
                            <Bar value={t.negative} color="bg-error" />
                          </div>
                        </td>
                        <td className="px-3 py-3.5 text-right text-on-surface-muted font-label text-label-md">
                          {t.delta == null ? '—' : `${t.delta > 0 ? '+' : ''}${t.delta.toFixed(1)}pp`}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="px-4 md:px-6 py-2.5 border-t border-outline-variant font-label text-label-sm text-on-surface-muted">
              {hasDelta
                ? 'WoW: change in share since the previous week, in percentage points.'
                : 'WoW: week-over-week change will appear once there is a run for the previous week.'}
            </p>
          <div className="bg-surface-header border-t border-outline-variant px-4 md:px-6 py-4 flex flex-col gap-3">
            <div className="flex items-center justify-between gap-4">
              <span className="font-body text-body-md text-on-surface-variant tabular-nums"><span className="font-headline text-title-md text-on-surface">Other</span> · {count(data.other)} reviews with no specific product area</span>
              <span className="font-label text-label-sm text-on-surface-muted">Unranked</span>
            </div>
            {data.other_terms.length > 0 && (
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-label text-label-sm text-on-surface-muted">Emerging terms in negative Other reviews:</span>
                {data.other_terms.map((term) => (
                  <span key={term} className="px-2.5 py-0.5 rounded-full bg-surface border border-outline-variant text-on-surface-variant font-label text-label-sm">{term}</span>
                ))}
              </div>
            )}
          </div>
          </Section>
          <ThemePanel key={`${data.run_id}/${selected.id}`} runId={data.run_id} themeId={selected.id} weeks={data.weeks} />
        </>
      )}
    </Page>
  );
}

function ThemePanel({ runId, themeId, weeks }: { runId: string; themeId: string; weeks: number }) {
  const { data, error } = useApi<ThemeDetail>(`/runs/${runId}/themes/${themeId}`);
  const [shown, setShown] = useState(3);
  if (error) return <ErrorState message={error} />;
  if (!data) return <Loading />;
  return (
    <Section id="theme-detail" tone="feature" icon="category" eyebrow={`Selected theme · Rank #${data.rank}`} title={data.label} description={data.description} flush>
      <div className="grid grid-cols-1 lg:grid-cols-2">
        <div className="p-4 md:p-6 flex flex-col gap-6">
          <div className="bg-tray-mint rounded-md p-4">
            <h3 className="font-mono text-eyebrow uppercase text-primary mb-1">Focus issue</h3>
            <div className="font-headline text-headline-sm text-on-surface">{data.focus ? capitalize(data.focus) : 'No recurring issue stood out.'}</div>
          </div>
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <h3 className="font-mono text-eyebrow uppercase text-on-surface-variant">{weeks}-week volume</h3>
              <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">{count(data.reviews)} reviews</span>
            </div>
            <Sparkline points={data.volume} />
            <div className="flex justify-between font-mono text-mono-sm text-on-surface-muted">
              <span>{data.volume[0]?.week}</span>
              <span>{data.volume.at(-1)?.week}</span>
            </div>
          </div>
        </div>
        <div className="p-4 md:p-6 bg-surface-header border-t lg:border-t-0 lg:border-l border-outline-variant flex flex-col gap-3">
          <h3 className="font-mono text-eyebrow uppercase text-on-surface-variant">Anonymous reviews</h3>
          {data.samples.length === 0 && <p className="text-body-sm text-on-surface-muted">No reviews in this theme are suitable to show.</p>}
          {data.samples.slice(0, shown).map((r, i) => (
            <article key={i} className="bg-surface border border-outline-variant rounded-sm p-3.5 flex flex-col gap-2">
              <p className="font-body text-body-md break-words">“{r.text}”</p>
              <div className="flex flex-wrap items-center justify-between gap-2 text-label-sm text-on-surface-muted tabular-nums">
                <span>{r.source} · ★{r.rating}</span>
                <span className="font-mono text-mono-sm">{longDate(r.date)}{r.app_version ? ` · v${r.app_version.replace(/^v/i, '')}` : ''}</span>
              </div>
            </article>
          ))}
          {shown < data.samples.length && (
            <button type="button" onClick={() => setShown((n) => n + 3)} className={cx('self-start text-primary hover:underline font-label text-label-md rounded-sm', focusRing)}>
              Show more reviews
            </button>
          )}
        </div>
      </div>
    </Section>
  );
}

function Sparkline({ points }: { points: ThemeDetail['volume'] }) {
  const W = 420, H = 96, pad = 6;
  const max = Math.max(1, ...points.map((p) => p.count));
  const xy = points.map((p, i) => ({
    ...p,
    x: pad + (i * (W - pad * 2)) / Math.max(1, points.length - 1),
    y: H - pad - (p.count / max) * (H - pad * 2),
  }));
  const last = xy.at(-1);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" role="img" aria-label={`Weekly review volume: ${points.map((p) => `${p.week} ${p.count}`).join(', ')}`}>
      <polyline fill="none" stroke="#00D09C" strokeWidth="2" strokeLinejoin="round" points={xy.map((p) => `${p.x},${p.y}`).join(' ')} />
      {xy.map((p) => (
        <circle key={p.week} cx={p.x} cy={p.y} r="8" fill="transparent"><title>{`${p.week}: ${p.count} reviews`}</title></circle>
      ))}
      {last && <circle cx={last.x} cy={last.y} r="4" fill="#006C4F"><title>{`${last.week}: ${last.count} reviews`}</title></circle>}
    </svg>
  );
}
