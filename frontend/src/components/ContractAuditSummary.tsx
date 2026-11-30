import type { ContractAuditSummary as Summary } from '../types'
import { humanize } from '../utils'

const finished = new Set(['done', 'partial', 'checks_only', 'unaudited'])

export function ContractAuditSummary({ audit }: { audit: Summary }) {
  const counts = audit.reviewed ? audit.counts : null
  return <div className="contract-audit-summary" data-state={audit.state} aria-label="Contract audit">
    <div><strong>Contract audit</strong><small>{finished.has(audit.state)
      ? (audit.reviewed ? 'Reviewers checked each row against its cited reference frames' : 'Measurements only, no reviewers')
      : audit.message || humanize(audit.state)}</small></div>
    {counts && <div className="requirement-progress-counts">
      <span className="passed">Clear <strong>{counts.clear}</strong></span>
      <span className="partial">Weak <strong>{counts.weak}</strong></span>
      <span className="failed">Not visible <strong>{counts.not_visible}</strong></span>
      {!!counts.unreviewed && <span>Unreviewed <strong>{counts.unreviewed}</strong></span>}
    </div>}
    {!!audit.notVisible.length && <p>Informational, outside the completion target: {audit.notVisible.join(', ')}</p>}
    {audit.fidelity && <p>Replay fidelity pass mark <strong>{audit.fidelity.target}/3</strong>
      {audit.fidelity.explainedR2 != null && ` · inputs explain R² ${audit.fidelity.explainedR2.toFixed(2)} of the camera`}
      {audit.fidelity.reason && <small>{audit.fidelity.reason}</small>}</p>}
    {!!audit.fragile.length && <p>Needs exact alignment or counts: {audit.fragile.slice(0, 5).map(item => item.id).join(', ')}
      {audit.fragile.length > 5 ? ` and ${audit.fragile.length - 5} more` : ''}</p>}
  </div>
}
