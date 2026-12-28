import { useEffect, useId, useRef, type ButtonHTMLAttributes, type ReactNode } from 'react';
import type { RunStatus, StepState } from '../api';
import { usePulse } from '../state';
import { ICONS, type IconName } from './icons';

export const cx = (...classes: (string | false | null | undefined)[]) => classes.filter(Boolean).join(' ');

export const focusRing = 'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-groww-green';

export function Icon({ name, className = 'text-body-lg' }: { name: IconName; className?: string }) {
  return (
    <svg viewBox="0 -960 960 960" width="1em" height="1em" fill="currentColor" className={cx('inline-block shrink-0 align-middle', className)} aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

type Variant = 'primary' | 'secondary';

export function buttonClass(variant: Variant = 'secondary', disabled = false) {
  const base = cx(
    'inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-sm font-label text-label-lg whitespace-nowrap transition-colors duration-state-change ease-state-change',
    focusRing,
  );
  if (disabled) return cx(base, 'bg-surface-container text-on-surface-muted border border-outline-variant cursor-not-allowed');
  return variant === 'primary'
    ? cx(base, 'bg-primary text-on-primary border border-primary hover:bg-secondary hover:border-secondary')
    : cx(base, 'bg-surface text-on-surface border border-tray-line shadow-card hover:bg-surface-container-low');
}

export function Button({
  variant = 'secondary',
  icon,
  children,
  className,
  disabled,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; icon?: IconName }) {
  return (
    <button type="button" disabled={disabled} className={cx(buttonClass(variant, disabled), className)} {...rest}>
      {icon && <Icon name={icon} className={cx('text-body-lg', variant === 'secondary' && !disabled && 'text-on-surface-variant')} />}
      {children}
    </button>
  );
}

export function ExternalButton({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className={buttonClass('secondary')}>
      <Icon name="open_in_new" className="text-body-lg text-on-surface-variant" />
      {children}
    </a>
  );
}

type Tone = 'success' | 'warning' | 'error' | 'neutral';
const TONES: Record<Tone, string> = {
  success: 'bg-success-container text-on-success-container',
  warning: 'bg-warning-container text-on-warning-container',
  error: 'bg-error-container text-on-error-container',
  neutral: 'bg-surface-container text-on-surface-variant',
};

export function Badge({ tone, children, icon, large }: { tone: Tone; children: ReactNode; icon?: IconName; large?: boolean }) {
  return (
    <span
      className={cx(
        'inline-flex items-center gap-1.5 px-2.5 rounded-full font-label whitespace-nowrap',
        large ? 'py-1 text-label-md' : 'py-0.5 text-label-sm',
        TONES[tone],
      )}
    >
      {icon && <Icon name={icon} className="text-body-sm" />}
      {children}
    </span>
  );
}

const STATUS: Record<RunStatus, { tone: Tone; label: string; icon: IconName }> = {
  validated: { tone: 'success', label: 'Validated', icon: 'check_circle' },
  delivered: { tone: 'success', label: 'Delivered', icon: 'check_circle' },
  failed: { tone: 'error', label: 'Failed', icon: 'error' },
  running: { tone: 'warning', label: 'In progress', icon: 'schedule' },
};

export function StatusBadge({ status, large }: { status: RunStatus; large?: boolean }) {
  const s = STATUS[status] ?? STATUS.running;
  return (
    <Badge tone={s.tone} large={large} icon={large ? s.icon : undefined}>
      {s.label}
    </Badge>
  );
}

export function StepBadge({ state }: { state: StepState }) {
  if (state === 'done') return <Badge tone="success">Done</Badge>;
  if (state === 'unknown') return <Badge tone="error">Needs review</Badge>;
  return <Badge tone="warning">Pending</Badge>;
}

export const surfaceClass = 'bg-surface border border-outline-variant rounded-md shadow-card';

type SectionTone = 'default' | 'feature' | 'accent' | 'open' | 'rail';
const SECTION_TONES: Record<SectionTone, { box: string; icon: string; title: string; eyebrow: string }> = {
  default: {
    box: 'bg-tray border border-tray-line rounded-xl p-1.5',
    icon: 'bg-surface border border-tray-line text-on-surface-variant',
    title: 'font-headline text-headline-md',
    eyebrow: 'text-on-surface-muted',
  },
  feature: {
    box: 'bg-tray border border-tray-line rounded-xl p-1.5',
    icon: 'bg-surface border border-tray-line text-primary',
    title: 'font-headline text-section-title',
    eyebrow: 'text-primary',
  },
  accent: {
    box: 'bg-tray-mint border border-tray-mint-line rounded-xl p-1.5',
    icon: 'bg-surface border border-tray-mint-line text-primary',
    title: 'font-headline text-section-title',
    eyebrow: 'text-primary',
  },
  open: {
    box: '',
    icon: 'bg-surface border border-tray-line text-on-surface-variant',
    title: 'font-headline text-section-title',
    eyebrow: 'text-on-surface-muted',
  },
  rail: {
    box: 'bg-tray border border-tray-line rounded-lg p-1',
    icon: 'text-on-surface-muted',
    title: 'font-mono text-eyebrow uppercase text-on-surface-variant',
    eyebrow: 'text-on-surface-muted',
  },
};

export function Section({
  id,
  title,
  description,
  eyebrow,
  icon,
  aside,
  children,
  tone = 'default',
  as: Tag = 'section',
  flush,
  bare,
  className = 'gap-4',
}: {
  id: string;
  title: ReactNode;
  description?: ReactNode;
  eyebrow?: ReactNode;
  icon?: IconName;
  aside?: ReactNode;
  children: ReactNode;
  tone?: SectionTone;
  as?: 'section' | 'article' | 'div';
  flush?: boolean;
  bare?: boolean;
  className?: string;
}) {
  const t = SECTION_TONES[tone];
  const rail = tone === 'rail';
  const open = tone === 'open';
  const headPad = open ? 'pb-5' : rail ? 'px-3 py-2' : 'px-3 pt-3 pb-4 md:px-4 md:pt-4';
  const panel = rail ? 'bg-surface border border-outline-variant rounded-md' : 'bg-surface border border-outline-variant rounded-lg';
  return (
    <Tag aria-labelledby={id} className={cx('flex flex-col', t.box)}>
      <header className={cx('flex flex-wrap justify-between gap-3', rail ? 'items-center' : 'items-end', headPad)}>
        <div className={cx('flex min-w-0', rail ? 'items-center gap-2' : 'items-start gap-3')}>
          {icon && (
            <span className={cx('flex items-center justify-center shrink-0', !rail && 'w-8 h-8 rounded-sm shadow-card', t.icon)} aria-hidden="true">
              <Icon name={icon} className={rail ? 'text-headline-sm' : 'text-[18px]'} />
            </span>
          )}
          <div className="min-w-0">
            {eyebrow && <div className={cx('font-mono text-eyebrow uppercase mb-1', t.eyebrow)}>{eyebrow}</div>}
            <h2 id={id} className={cx(!rail && 'text-on-surface', t.title)}>{title}</h2>
            {description && <p className="font-body text-body-sm text-on-surface-variant mt-1">{description}</p>}
          </div>
        </div>
        {aside}
      </header>
      {bare || open ? (
        <div className={cx('flex flex-col flex-1', className)}>{children}</div>
      ) : flush ? (
        <div className={cx(panel, 'overflow-hidden flex-1')}>{children}</div>
      ) : (
        <div className={cx(panel, 'flex flex-col flex-1', rail ? 'p-4' : 'p-4 md:p-5', className)}>{children}</div>
      )}
    </Tag>
  );
}

export function Page({ title, children, narrow, gap = 'gap-8' }: { title: string; children: ReactNode; narrow?: boolean; gap?: string }) {
  useEffect(() => {
    document.title = `${title} — Groww Weekly Pulse`;
  }, [title]);
  return (
    <main className={cx('flex-1 min-w-0 w-full px-4 py-6 md:px-8 md:py-8 flex flex-col', narrow ? 'max-w-4xl' : 'max-w-6xl', gap)}>
      {children}
    </main>
  );
}

export function PageHeader({ title, subtitle, actions, meta }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; meta?: ReactNode }) {
  return (
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div className="flex flex-col gap-1.5 min-w-0">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="font-headline text-headline-lg text-on-surface">{title}</h1>
          {meta}
        </div>
        {subtitle && <p className="font-body text-body-md text-on-surface-variant tabular-nums">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2.5">{actions}</div>}
    </header>
  );
}

export function WeekSelect({ includeCurrent }: { includeCurrent?: boolean }) {
  const { list, runId, selectRun } = usePulse();
  const id = useId();
  if (!list) return null;
  const ids = list.runs.map((r) => r.run_id);
  if (includeCurrent && !ids.includes(list.current)) {
    ids.push(list.current);
    ids.sort().reverse();
  }
  if (!ids.length) return null;
  return (
    <>
      <label htmlFor={id} className="sr-only">Select week</label>
      <select
        id={id}
        value={runId && ids.includes(runId) ? runId : ids[0]}
        onChange={(e) => selectRun(e.target.value)}
        className="bg-surface border border-outline-variant rounded-sm pl-3 pr-9 py-1.5 text-label-md font-label text-on-surface focus:outline-none focus:ring-2 focus:ring-groww-green focus:border-outline-variant tabular-nums"
      >
        {ids.map((rid) => (
          <option key={rid} value={rid}>{rid}</option>
        ))}
      </select>
    </>
  );
}

export function Banner({ tone, title, children }: { tone: 'error' | 'warning' | 'success'; title?: ReactNode; children?: ReactNode }) {
  const styles = {
    error: ['bg-error-container border-error/30 text-on-error-container', 'error', 'text-error'],
    warning: ['bg-warning-container border-warning/30 text-on-warning-container', 'info', 'text-warning'],
    success: ['bg-success-container border-success/20 text-on-success-container', 'check_circle', 'text-success'],
  }[tone] as [string, IconName, string];
  return (
    <div role={tone === 'error' ? 'alert' : 'status'} className={cx('border rounded-md p-4 flex items-start gap-3', styles[0])}>
      <Icon name={styles[1]} className={cx('text-headline-md', styles[2])} />
      <div className="flex flex-col gap-0.5 min-w-0 flex-1">
        {title && <div className="font-headline text-title-md">{title}</div>}
        {children && <div className="font-body text-body-md break-words">{children}</div>}
      </div>
    </div>
  );
}

export function Loading() {
  return (
    <div role="status" className={cx(surfaceClass, 'p-8 text-body-md text-on-surface-muted')}>
      Loading…
    </div>
  );
}

export function ErrorState({ message }: { message: string }) {
  const { refresh } = usePulse();
  return (
    <Banner tone="error" title="Something went wrong">
      <p>{message}</p>
      <Button className="mt-3" onClick={refresh}>Try again</Button>
    </Banner>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className={cx(surfaceClass, 'p-8 flex flex-col items-start gap-2')}>
      <h2 className="font-headline text-headline-md text-on-surface">{title}</h2>
      <div className="text-body-md text-on-surface-variant">{children}</div>
    </div>
  );
}

export function Modal({
  title,
  subtitle,
  onClose,
  children,
  footer,
  busy,
  wide,
}: {
  title: string;
  subtitle?: string;
  onClose: () => void;
  children: ReactNode;
  footer: ReactNode;
  busy?: boolean;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-labelledby={id}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      onClick={(e) => {
        if (e.target === ref.current && !busy) onClose();
      }}
      className={cx(
        'bg-surface text-on-surface border border-outline-variant rounded-md p-0 w-[calc(100%-2rem)] shadow-lg backdrop:bg-on-surface/40 overflow-hidden',
        wide ? 'max-w-2xl' : 'max-w-lg',
      )}
    >
      <div className="flex flex-col max-h-[85vh]">
        <header className="flex items-start justify-between gap-4 p-6 border-b border-outline-variant">
          <div>
            <h2 id={id} className="font-headline text-headline-md text-on-surface">{title}</h2>
            {subtitle && <p className="font-body text-body-sm text-on-surface-variant mt-1">{subtitle}</p>}
          </div>
          <button
            type="button"
            aria-label="Close dialog"
            onClick={onClose}
            disabled={busy}
            className={cx('inline-flex items-center justify-center w-8 h-8 shrink-0 rounded-sm text-on-surface-variant hover:bg-surface-container disabled:opacity-40', focusRing)}
          >
            <Icon name="close" className="text-headline-md" />
          </button>
        </header>
        <div className="p-6 flex flex-col gap-5 overflow-y-auto">{children}</div>
        <footer className="flex flex-wrap items-center justify-end gap-3 px-6 py-4 bg-surface-container-low border-t border-outline-variant">
          {footer}
        </footer>
      </div>
    </dialog>
  );
}

export function Bar({ value, color = 'bg-groww-green', className = 'w-12 h-1.5' }: { value: number; color?: string; className?: string }) {
  return (
    <div className={cx('rounded-full bg-surface-container overflow-hidden', className)}>
      <div className={cx('h-full rounded-full', color)} style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  );
}
