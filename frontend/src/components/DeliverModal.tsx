import { useState, type ReactNode } from 'react';
import { api, type Delivery, type RunDetail } from '../api';
import { count, errorMessage } from '../format';
import { usePulse } from '../state';
import { Banner, Button, Icon, Modal } from './ui';

export function canDeliver(run: RunDetail) {
  return (
    run.status === 'validated' &&
    run.note !== null &&
    run.validation?.passed === true &&
    !run.delivery.pending_step &&
    run.delivery.doc_url !== null
  );
}

export function DeliverModal({ run, onClose }: { run: RunDetail; onClose: () => void }) {
  const { refresh } = usePulse();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const d = run.delivery;
  const agent = d.mode === 'agent';

  async function send() {
    setBusy(true);
    setError(null);
    try {
      await api.deliver(run.run_id);
      refresh();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
      refresh();
    }
  }

  const themes = run.note?.themes.map((t) => `${t.label} (${t.share_pct}%)`).join(', ');
  const blocked = Boolean(error) || Boolean(d.pending_step);

  return (
    <Modal
      title="Deliver weekly pulse"
      subtitle="Confirm delivery to email and the running Google Doc."
      onClose={onClose}
      busy={busy}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>{error ? 'Close' : 'Cancel'}</Button>
          {!blocked && (
            <Button variant="primary" icon="send" onClick={send} disabled={busy}>
              {busy ? 'Sending…' : agent ? 'Create request' : 'Send now'}
            </Button>
          )}
        </>
      }
    >
      <dl className="grid grid-cols-1 gap-3">
        <Row label="Email subject">{d.subject}</Row>
        <Row label="Recipient"><span className="font-mono text-mono-sm break-all">{d.recipient}</span></Row>
        <Row label="Target Google Doc">
          {d.doc_url && (
            <a href={d.doc_url} target="_blank" rel="noreferrer" className="text-primary hover:underline">{d.doc_label}</a>
          )}
        </Row>
      </dl>
      <div className="bg-surface-container-low border border-outline-variant rounded-sm p-4 flex flex-col gap-2 text-body-sm tabular-nums">
        <div className="font-label text-label-sm text-on-surface-muted">Preview of the note</div>
        <p className="text-on-surface">
          <strong className="font-semibold">{run.week_label}</strong> · {count(run.reviews)} English Play Store reviews analysed.
        </p>
        <p className="text-on-surface-variant">
          Top themes: {themes}. 3 verbatim quotes and 3 actions validated ({run.validation?.word_count} / {run.validation?.max_words} words).
        </p>
      </div>
      {d.doc === 'done' && (
        <p className="text-body-sm text-on-surface-variant">This note is already in the Google Doc, so only the email will be sent.</p>
      )}
      <div className="bg-warning-container rounded-sm px-3.5 py-2.5 flex items-start gap-2.5 text-on-warning-container text-body-sm">
        <Icon name="info" className="text-body-lg mt-0.5" />
        <span>
          {agent
            ? 'Agent mode writes a delivery request for an MCP-capable agent to carry out.'
            : 'The email is sent immediately and each week can be delivered only once.'}
        </span>
      </div>
      {busy && <p role="status" className="text-body-sm text-on-surface-muted">Contacting the delivery server. This can take a minute if it is waking up.</p>}
      {error && <Banner tone="error" title="Delivery did not complete">{error}</Banner>}
    </Modal>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4">
      <dt className="font-label text-label-md text-on-surface-variant shrink-0">{label}</dt>
      <dd className="font-body text-body-sm text-on-surface text-right min-w-0">{children}</dd>
    </div>
  );
}

export function PendingDelivery({ runId, delivery }: { runId: string; delivery: Delivery }) {
  const { refresh } = usePulse();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const step = delivery.pending_step;
  if (!step) return null;

  async function resolve(choice: 'done' | 'retry' | 'doc-only') {
    setBusy(true);
    setError(null);
    try {
      await api.resolve(runId, choice);
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const where = step === 'append_doc' ? 'the Google Doc' : step === 'send_email' ? 'your Gmail Sent folder' : 'the Google Doc and Gmail';
  return (
    <Banner tone="error" title={`Delivery needs review for ${runId}`}>
      <p>
        {step === 'agent'
          ? `A delivery request is waiting in out/${runId}/delivery_request.json.`
          : `The outcome of the last ${step === 'append_doc' ? 'Google Doc append' : 'email send'} is unknown.`}{' '}
        Check {where}, then record what happened.
      </p>
      <div className="flex flex-wrap gap-2 mt-3">
        <Button disabled={busy} onClick={() => resolve('done')}>It happened</Button>
        {step === 'agent' && delivery.doc !== 'done' && (
          <Button disabled={busy} onClick={() => resolve('doc-only')}>Only the Doc was updated</Button>
        )}
        <Button disabled={busy} onClick={() => resolve('retry')}>It did not happen</Button>
      </div>
      {error && <p className="mt-2">{error}</p>}
    </Banner>
  );
}
