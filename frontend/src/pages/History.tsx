import { useState } from 'react';
import { Link } from 'react-router';
import type { Trends } from '../api';
import { Empty, ErrorState, Loading, Page, PageHeader, Section, StatusBadge } from '../components/ui';
import { count, dateRange, shortWeek } from '../format';
import { useApi, usePulse } from '../state';

const COLORS = ['#006C4F', '#1E293B', '#00D09C'];

export function History() {
  const { list } = usePulse();
  const runs = list?.runs ?? [];
  const latest = runs[0];
  const trends = useApi<Trends>(latest ? `/runs/${latest.run_id}/trends` : null);

  return (
    <Page title="History">
      <PageHeader title="History" subtitle="Weekly theme share across the analysis window and archive of weekly pulse runs." />
      {!latest ? (
        <Empty title="No weekly runs yet">Runs will be listed here after the first one completes.</Empty>
      ) : (
        <>
          {trends.error ? <ErrorState message={trends.error} /> : trends.data ? <TrendChart data={trends.data} /> : <Loading />}
          <Section id="runs-list-title" title="Past weekly runs" description={`${runs.length} ${runs.length === 1 ? 'run' : 'runs'} in the archive`} icon="history" flush>
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse md:[&_tr>*:first-child]:pl-6 md:[&_tr>*:last-child]:pr-6">
                <thead className="border-b border-outline-variant">
                  <tr className="text-on-surface-muted font-mono text-eyebrow uppercase">
                    <th scope="col" className="px-4 py-3 font-medium">Week</th>
                    <th scope="col" className="px-4 py-3 font-medium">Top 3 themes</th>
                    <th scope="col" className="px-4 py-3 font-medium text-right">Reviews</th>
                    <th scope="col" className="px-4 py-3 font-medium">Status</th>
                    <th scope="col" className="px-4 py-3 font-medium text-right">Links</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-outline-variant tabular-nums">
                  {runs.map((r) => (
                    <tr key={r.run_id} className="hover:bg-surface-container-low transition-colors duration-state-change">
                      <td className="px-4 py-4 whitespace-nowrap">
                        <div className="font-headline text-title-md">{r.run_id}</div>
                        <div className="font-body text-body-sm text-on-surface-muted">{shortWeek(r.week_start, r.week_end)}</div>
                      </td>
                      <td className="px-4 py-4">
                        <div className="flex flex-wrap gap-1.5">
                          {r.top_themes.map((t) => (
                            <span key={t.id} className="px-2 py-0.5 rounded-full bg-surface-container text-on-surface font-label text-label-sm whitespace-nowrap">{t.label} ({t.share}%)</span>
                          ))}
                        </div>
                      </td>
                      <td className="px-4 py-4 text-right whitespace-nowrap text-body-md">{count(r.reviews)}</td>
                      <td className="px-4 py-4 whitespace-nowrap"><StatusBadge status={r.status} /></td>
                      <td className="px-4 py-4 text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-3 font-label text-label-md">
                          {r.has_note ? (
                            <Link to={`/?run=${r.run_id}`} className="text-primary hover:underline">View note</Link>
                          ) : (
                            <Link to={`/pipeline?run=${r.run_id}`} className="text-primary hover:underline">View pipeline</Link>
                          )}
                          {r.delivery.doc === 'done' && r.delivery.doc_url && (
                            <a href={r.delivery.doc_url} target="_blank" rel="noreferrer" className="text-primary hover:underline">Doc</a>
                          )}
                          <span className={r.delivery.email === 'unknown' ? 'text-error' : 'text-on-surface-muted'}>
                            {r.delivery.email === 'done' ? 'Email sent' : r.delivery.email === 'unknown' ? 'Email needs review' : 'Email pending'}
                          </span>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {runs.length === 1 && (
              <p className="px-4 py-5 border-t border-outline-variant bg-surface-container-low text-center font-body text-body-sm text-on-surface-muted">
                This is the first weekly run. Future runs will appear here.
              </p>
            )}
          </Section>
        </>
      )}
    </Page>
  );
}

function TrendChart({ data }: { data: Trends }) {
  const [hidden, setHidden] = useState<string[]>([]);
  const [hover, setHover] = useState<number | null>(null);
  const W = 860, H = 230, top = 20, bottom = 200, left = 60, right = 830;
  const peak = Math.max(10, ...data.series.flatMap((s) => s.shares));
  const step = peak > 40 ? 20 : 10;
  const ceiling = Math.ceil(peak / step) * step;
  const ticks = Array.from({ length: ceiling / step + 1 }, (_, i) => i * step);
  const n = data.weeks.length;
  const x = (i: number) => left + (i * (right - left)) / Math.max(1, n - 1);
  const y = (v: number) => bottom - (v / ceiling) * (bottom - top);
  const series = data.series.map((s, i) => ({ ...s, color: COLORS[i % COLORS.length] }));
  const visible = series.filter((s) => !hidden.includes(s.id));

  return (
    <Section id="trend-chart-title" tone="feature" title="Share of each week's reviews by theme" description={`Classified reviews posted in each week, ${dateRange(data.start, data.end)}`} icon="monitoring">
      <div className="flex flex-wrap items-center gap-2 text-label-md text-on-surface-variant">
        {series.map((s) => {
          const off = hidden.includes(s.id);
          return (
            <button
              key={s.id}
              type="button"
              aria-pressed={!off}
              onClick={() => setHidden((h) => (off ? h.filter((id) => id !== s.id) : [...h, s.id]))}
              className={`flex items-center gap-2 px-2.5 py-1 rounded-full border border-outline-variant bg-surface-header ${off ? 'opacity-40' : ''}`}
            >
              <span className="w-2.5 h-2.5 rounded-full inline-block" style={{ background: s.color }} />
              {s.label}
            </button>
          );
        })}
      </div>
      <div className="overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full min-w-[560px] h-auto" role="img" aria-label={`Line chart of weekly theme share from ${data.weeks[0]} to ${data.weeks.at(-1)}`} onMouseLeave={() => setHover(null)}>
          {ticks.map((t) => (
            <g key={t}>
              <line x1="40" y1={y(t)} x2="840" y2={y(t)} stroke="#E2E8F0" />
              <text x="32" y={y(t) + 4} textAnchor="end" fill="#64748B" fontSize="11" fontFamily="Inter, sans-serif">{t}%</text>
            </g>
          ))}
          {hover != null && <line x1={x(hover)} y1={top} x2={x(hover)} y2={bottom} stroke="#CBD5E1" />}
          {visible.map((s) => (
            <g key={s.id}>
              <polyline fill="none" stroke={s.color} strokeWidth="2" strokeLinejoin="round" points={s.shares.map((v, i) => `${x(i)},${y(v)}`).join(' ')} />
              {hover != null && <circle cx={x(hover)} cy={y(s.shares[hover])} r="3.5" fill={s.color} />}
            </g>
          ))}
          {data.weeks.map((w, i) => (
            <g key={w}>
              <text x={x(i)} y="222" textAnchor="middle" fill={i === n - 1 ? '#1E293B' : '#64748B'} fontWeight={i === n - 1 ? 600 : 400} fontSize="11" fontFamily="Inter, sans-serif">{w}</text>
              <rect x={x(i) - (right - left) / n / 2} y={top} width={(right - left) / n} height={bottom - top} fill="transparent" onMouseEnter={() => setHover(i)} />
            </g>
          ))}
        </svg>
      </div>
      <div className="min-h-4 flex flex-wrap gap-x-4 gap-y-1 text-label-sm text-on-surface-variant tabular-nums" aria-live="polite">
        {hover == null ? (
          <span className="text-on-surface-muted">Hover over the chart to see each week's values. Select a legend item to hide it.</span>
        ) : (
          <>
            <span className="font-mono text-mono-sm text-on-surface">{data.weeks[hover]}</span>
            {visible.map((s) => <span key={s.id}>{s.label}: {s.shares[hover].toFixed(1)}%</span>)}
          </>
        )}
      </div>
    </Section>
  );
}
