import { Activity, Trash2 } from 'lucide-react'
import { useFocusScope } from './useFocusScope'

export function DeleteConfirmation({ title, description, confirmLabel, pending, error, onCancel, onConfirm, permanent = false }: {
  title: string; description: string; confirmLabel: string; pending: boolean; error: Error | null; onCancel: () => void; onConfirm: () => void;
  /** The files are deleted for good, not moved to a recovery folder. */
  permanent?: boolean;
}) {
  const close = () => { if (!pending) onCancel() }
  const focus = useFocusScope(true, close)
  return <div ref={focus} className="dialog-layer" role="presentation">
    <button className="dialog-scrim" tabIndex={-1} disabled={pending} onClick={close} aria-label="Cancel deletion" />
    <section className="delete-project-dialog" role="dialog" aria-modal="true" aria-labelledby="delete-confirmation-title" aria-describedby="delete-confirmation-description">
      <h2 id="delete-confirmation-title">{title}</h2>
      <p id="delete-confirmation-description">{description}</p>
      {!permanent && <p className="muted">Files are retained; this does not free disk space.</p>}
      {error && <p className="inline-error" role="alert">{error.message}</p>}
      <footer><button className="button secondary" autoFocus disabled={pending} onClick={close}>Cancel</button><button className="button primary delete-project-confirm" disabled={pending} onClick={onConfirm}>{pending ? <Activity size={15} className="spin" /> : <Trash2 size={15} />}{pending ? 'Deleting…' : confirmLabel}</button></footer>
    </section>
  </div>
}
