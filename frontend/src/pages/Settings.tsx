import { useState, type ChangeEvent } from 'react';
import { api, type ImportResult, type Settings as SettingsData } from '../api';
import { Badge, Banner, buttonClass, Button, cx, ErrorState, Icon, Loading, Modal, Page, PageHeader, Section } from '../components/ui';
import { count, errorMessage } from '../format';
import { useApi, usePulse } from '../state';

export function Settings() {
  const { readOnly } = usePulse();
  const { data, error } = useApi<SettingsData>('/settings');
  return (
    <Page title="Settings" narrow gap="gap-6">
      <PageHeader
        title="Settings"
        subtitle={readOnly
          ? 'Configuration for review sources, analysis window, and privacy retention.'
          : 'Configuration for review sources, analysis window, delivery targets, and privacy retention.'}
      />
      {error ? <ErrorState message={error} /> : !data ? <Loading /> : <SettingsBody key={data.weeks} initial={data} />}
    </Page>
  );
}

function SettingsBody({ initial }: { initial: SettingsData }) {
  const { refresh, readOnly } = usePulse();
  const [settings, setSettings] = useState(initial);
  const [weeks, setWeeks] = useState(initial.weeks);
  const [saving, setSaving] = useState(false);
  const [saveState, setSaveState] = useState<{ ok: boolean; text: string } | null>(null);
  const [uploading, setUploading] = useState(false);
  const [upload, setUpload] = useState<{ result?: ImportResult; error?: string; name: string } | null>(null);

  async function save() {
    setSaving(true);
    setSaveState(null);
    try {
      setSettings(await api.saveWeeks(weeks));
      setSaveState({
        ok: true,
        text: settings.scheduler
          ? 'Saved locally. Push config/pulse.yaml to GitHub for scheduled runs to use it.'
          : 'Saved. New runs will use this window.',
      });
    } catch (err) {
      setSaveState({ ok: false, text: errorMessage(err) });
    } finally {
      setSaving(false);
    }
  }

  async function onFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setUploading(true);
    setUpload(null);
    try {
      setUpload({ name: file.name, result: await api.importFile(file) });
      refresh();
    } catch (err) {
      setUpload({ name: file.name, error: errorMessage(err) });
    } finally {
      setUploading(false);
    }
  }

  const play = settings.sources.includes('play_store');
  const r = upload?.result;
  return (
    <>
      <Section id="sources-heading" title="Sources" description="Where reviews come from" icon="database">
        <div className="divide-y divide-outline-variant">
          <div className="pb-4 flex items-center justify-between gap-4">
            <div>
              <div className="font-headline text-title-md">Google Play Store</div>
              <div className="font-body text-body-sm text-on-surface-variant">Public English reviews, {settings.min_words}+ words</div>
            </div>
            <Badge tone={play ? 'success' : 'neutral'} large>{play ? 'Enabled' : 'Disabled'}</Badge>
          </div>
          <div className={cx(readOnly ? 'pt-4' : 'py-4', 'flex items-center justify-between gap-4')}>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-headline text-title-md text-on-surface-variant">Apple App Store</span>
                <Badge tone="warning">Coming in v2</Badge>
              </div>
              <div className="font-body text-body-sm text-on-surface-muted">iOS App Store review ingestion is disabled in v1</div>
            </div>
            <Badge tone="neutral" large>Disabled</Badge>
          </div>
          {!readOnly && (
            <div className="pt-4 flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div className="min-w-0">
                  <div className="font-headline text-title-md">CSV / JSON import</div>
                  <div className="font-body text-body-sm text-on-surface-variant">
                    Import a manual review export. Required columns: <span className="font-mono text-mono-sm">{settings.import_columns.join(', ')}</span>
                  </div>
                </div>
                <label className={cx(buttonClass('secondary', uploading), !uploading && 'cursor-pointer', 'focus-within:ring-2 focus-within:ring-groww-green')}>
                  <Icon name="upload_file" className="text-body-lg text-on-surface-variant" />
                  {uploading ? 'Importing…' : 'Upload file'}
                  <input type="file" accept=".csv,.json,.jsonl" className="sr-only" disabled={uploading} onChange={onFile} />
                </label>
              </div>
              {upload?.error && <Banner tone="error" title={`Could not import ${upload.name}`}>{upload.error}</Banner>}
              {r && (
                <Banner tone={r.inserted + r.updated > 0 ? 'success' : 'warning'} title={`Imported ${upload!.name}`}>
                  {count(r.fetched)} {r.fetched === 1 ? 'review' : 'reviews'} in the current {settings.weeks}-week window: {count(r.inserted)} added, {count(r.updated)} updated, {count(r.unchanged)} unchanged,{' '}
                  {count(r.duplicates)} duplicates, {count(r.too_short)} too short, {count(r.other_language)} not English
                  {r.skipped ? `, ${count(r.skipped)} invalid rows skipped` : ''}.
                </Banner>
              )}
            </div>
          )}
        </div>
      </Section>

      <Section id="window-heading" title="Analysis window & schedule" description="How far back each run looks and when it runs" icon="calendar_month" className="gap-5">
        {readOnly ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-body text-body-md">Rolling analysis window</span>
            <span className="font-mono text-mono-sm tabular-nums">{settings.weeks} weeks</span>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <label htmlFor="window-slider" className="font-body text-body-md">Rolling analysis window</label>
              <output htmlFor="window-slider" className="font-mono text-mono-sm text-primary tabular-nums">{weeks} weeks (8–12)</output>
            </div>
            <input id="window-slider" type="range" min={8} max={12} step={1} value={weeks} onChange={(e) => { setWeeks(Number(e.target.value)); setSaveState(null); }} className="w-full accent-primary" />
            <div className="flex justify-between text-label-sm text-on-surface-muted tabular-nums">
              <span>8 weeks</span><span>10 weeks</span><span>12 weeks</span>
            </div>
            {(weeks !== settings.weeks || saveState) && (
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p role="status" className={cx('text-body-sm', saveState ? (saveState.ok ? 'text-primary' : 'text-error') : 'text-on-surface-muted')}>
                  {saveState?.text ?? 'Existing runs keep the window they were analysed with.'}
                </p>
                {weeks !== settings.weeks && (
                  <div className="flex gap-2">
                    <Button onClick={() => setWeeks(settings.weeks)} disabled={saving}>Reset</Button>
                    <Button variant="primary" onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</Button>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
        <div className="pt-4 border-t border-outline-variant flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-body text-body-md">Automated schedule</span>
            <span className="flex items-center gap-2">
              <span className="font-mono text-mono-sm">{settings.schedule}</span>
              {settings.scheduler ? <Badge tone="success">{settings.scheduler.name}</Badge> : <Badge tone="neutral">Not set up yet</Badge>}
            </span>
          </div>
          {settings.scheduler && (
            <p className="text-body-sm text-on-surface-variant">
              Each run covers the week that just ended and delivers the note automatically.
              {settings.scheduler.url && (
                <>
                  {' '}
                  <a href={settings.scheduler.url} target="_blank" rel="noreferrer" className="text-primary hover:underline">Open the workflow</a>
                </>
              )}
            </p>
          )}
          {settings.scheduler?.url && !readOnly && <SyncState />}
        </div>
      </Section>

      {(!readOnly || settings.recipient || settings.doc_url) && (
        <Section id="delivery-heading" title="Delivery" description="Where each weekly note is sent" icon="send">
          <div className="divide-y divide-outline-variant">
            {settings.recipient && (
              <div className="pb-3.5 flex flex-wrap items-center justify-between gap-4">
                <span className="font-body text-body-md text-on-surface-variant">Fixed email recipient</span>
                <span className="font-mono text-mono-sm break-all">{settings.recipient}</span>
              </div>
            )}
            {(!readOnly || settings.doc_url) && (
              <div className={cx(settings.recipient && 'pt-3.5', 'flex flex-wrap items-center justify-between gap-4')}>
                <span className="font-body text-body-md text-on-surface-variant">Running Google Doc</span>
                {settings.doc_url ? (
                  <a href={settings.doc_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-primary hover:underline font-label text-label-lg">
                    {settings.doc_label}
                    <Icon name="open_in_new" />
                  </a>
                ) : (
                  <span className="text-body-sm text-on-surface-muted">Not configured</span>
                )}
              </div>
            )}
          </div>
        </Section>
      )}

      <Section
        id="privacy-heading"
        title="Privacy"
        description="How reviewer data is handled"
        icon="shield"
        aside={<span className="font-mono text-mono-sm tabular-nums">Retention: {settings.retention_weeks} weeks</span>}
      >
        <p className="font-body text-body-md text-on-surface-variant">
          Reviewer identities are never stored. Names, avatars, initials, emails, and Play Store reviewer IDs are stripped before ingestion.
        </p>
      </Section>
    </>
  );
}

function SyncState() {
  const { refresh, job } = usePulse();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  async function sync() {
    setBusy(true);
    setResult(null);
    try {
      await api.syncState();
      setResult({ ok: true, text: 'Local data now matches the latest GitHub run.' });
      refresh();
    } catch (err) {
      setResult({ ok: false, text: errorMessage(err) });
    } finally {
      setBusy(false);
      setConfirm(false);
    }
  }

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span className="text-body-sm text-on-surface-variant">This app shows a local copy of the scheduled runs.</span>
        <Button onClick={() => setConfirm(true)} disabled={job?.state === 'running'}>Sync from GitHub</Button>
      </div>
      {result && <Banner tone={result.ok ? 'success' : 'error'} title={result.ok ? 'Synced' : 'Could not sync'}>{result.text}</Banner>}
      {confirm && (
        <Modal
          title="Sync from GitHub?"
          onClose={() => setConfirm(false)}
          busy={busy}
          footer={
            <>
              <Button onClick={() => setConfirm(false)} disabled={busy}>Cancel</Button>
              <Button variant="primary" onClick={sync} disabled={busy}>{busy ? 'Syncing…' : 'Sync'}</Button>
            </>
          }
        >
          <p className="text-body-md text-on-surface-variant">
            Local runs and reviews will be replaced with the shared GitHub data. The current local copy is kept in data/backup.
          </p>
        </Modal>
      )}
    </>
  );
}
