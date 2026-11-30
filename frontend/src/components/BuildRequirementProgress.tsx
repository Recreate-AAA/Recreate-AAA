import type { BuildRequirementProgress as Progress, IndependentReviewSummary, RequirementBlocker, TaxonomyDiagnostics } from '../types'
import { humanize } from '../utils'
import { ContractAuditSummary } from './ContractAuditSummary'

const runtimeLabels: Record<string, string> = {
  startup: 'Startup', core_controls: 'Core controls', main_flow: 'Main gameplay flow',
  terminal_transition: 'End state', public_input_trace: 'Reference input trace',
}

export function BuildRequirementProgress({ progress, taxonomyDiagnostics }: {
  progress?: Progress | null; taxonomyDiagnostics?: TaxonomyDiagnostics
}) {
  if (progress?.scoredBy === 'independent_review') return <ReviewedProgress progress={progress} />
  const measurable = progress?.total != null && progress.percentage != null
  return <section className="build-requirement-progress" aria-label="Requirement progress">
    <div className="requirement-progress-heading">
      <div><strong>Requirements passed</strong><small>Builder self-checks</small></div>
      {measurable ? <strong>{progress.passed} / {progress.total} <span>({progress.percentage}%)</span></strong>
        : <span>{progress?.state === 'unavailable' ? 'Report unavailable' : 'Awaiting requirement checks'}</span>}
    </div>
    {measurable && <>
      <div className="job-meter" role="progressbar" aria-label="Requirements passed" aria-valuemin={0} aria-valuemax={progress.total!} aria-valuenow={progress.passed!} aria-valuetext={`${progress.passed} of ${progress.total} requirements passed`}>
        <i style={{ width: `${progress.percentage}%` }} />
      </div>
      <div className="requirement-progress-counts">
        <span className="passed">Passed <strong>{progress.passed}</strong></span>
        <span className="partial">Partial <strong>{progress.partial}</strong></span>
        <span className="failed">Failed <strong>{progress.failed}</strong></span>
        {!!progress.blockedByDependencies && <span className="failed">Blocked by prerequisites <strong>{progress.blockedByDependencies}</strong></span>}
        <span>Pending <strong>{progress.pending}</strong></span>
      </div>
    </>}
    {progress?.requiredPassed != null && <p>Target: {progress.targetPercent}% · {progress.requiredPassed} of {progress.total} must pass.
      {!!progress.informational && ` ${progress.informational} informational ${progress.informational === 1 ? 'row is' : 'rows are'} not visible in the reference and do not count.`}
      {progress.targetSatisfied && (progress.runtimeSatisfied ? ' Requirement target and core runtime checks reported passed.' : ' Requirement target reached; core runtime checks still need to pass.')}
    </p>}
    {!!progress?.blockedByDependencies && <p className="requirement-progress-warning">
      {progress.blockedByDependencies} of {progress.reportedPassed} reported passes wait on a prerequisite that did not happen
      {progress.blockedRequirementIds?.length ? `: ${progress.blockedRequirementIds.slice(0, 5).map(id => blockedLabel(id, progress.blockedBy?.[id])).join(', ')}${progress.blockedRequirementIds.length > 5 ? '…' : ''}` : ''}.
    </p>}
    {!!progress?.runtimeChecks.length && <ul className="requirement-runtime-checks" aria-label="Runtime checks">
      {progress.runtimeChecks.map(check => <li key={check.id} data-status={check.status}><span>{runtimeLabels[check.id] ?? humanize(check.id)}</span><strong>{humanize(check.status)}</strong></li>)}
    </ul>}
    {progress?.independentReview && <IndependentReview review={progress.independentReview} />}
    {progress?.contractAudit && <ContractAuditSummary audit={progress.contractAudit} />}
    {progress?.warnings.map(warning => <p className="requirement-progress-warning" key={warning}>{warning}</p>)}
    {taxonomyDiagnostics && <details className="requirement-taxonomy-summary">
      <summary>Requirements by domain · {taxonomyDiagnostics.annotated_requirement_count} annotated · {taxonomyDiagnostics.unclassified.total} unclassified</summary>
      <p>Builder self-checks across all {taxonomyDiagnostics.requirement_count} requirements in this snapshot. Each requirement counts once; instance and runtime checks are separate.</p>
      {!!taxonomyDiagnostics.invalid_requirement_ids.length && <p>Invalid labels on {taxonomyDiagnostics.invalid_requirement_ids.length} requirements are counted as unclassified.</p>}
      <div className="bph-table-scroll"><table>
        <caption>Builder requirement states by primary domain</caption>
        <thead><tr><th scope="col">Domain</th><th scope="col">Requirements</th>
          {['passed', 'partial', 'failed', 'pending', 'unavailable', 'needs_recheck'].map(status => <th scope="col" key={status}>{humanize(status)}</th>)}
        </tr></thead>
        <tbody>{[...Object.entries(taxonomyDiagnostics.domains), ['Unclassified', taxonomyDiagnostics.unclassified] as const].map(([domain, row]) =>
          <tr key={domain}><th scope="row">{humanize(domain)}</th><td>{row.total}</td>
            {['passed', 'partial', 'failed', 'pending', 'unavailable', 'needs_recheck'].map(status => <td key={status}>{row.counts[status] ?? 0}</td>)}
          </tr>)}</tbody>
      </table></div>
    </details>}
    <small className="requirement-progress-note">{progress?.updatedAt && <>Last report: <time dateTime={progress.updatedAt}>{new Date(progress.updatedAt).toLocaleString()}</time>. </>}
      {progress?.independentReview
        ? 'Counts above are the builder\'s self-checks; the independent review grades the official replay against the reference.'
        : 'This measures reported verification, not elapsed work or overall visual fidelity. No independent Judge.'}
    </small>
  </section>
}

// One score: the independent review grades every requirement, the builder reports runtime checks only.
function ReviewedProgress({ progress }: { progress: Progress }) {
  const review = progress.independentReview
  return <section className="build-requirement-progress" aria-label="Requirement progress">
    <div className="requirement-progress-heading">
      <div><strong>Requirements confirmed</strong><small>Independent reviewers · official replay</small></div>
      {review ? <strong>{review.counts.pass} / {review.total} <span>({review.confirmed_percent}%)</span></strong>
        : <span>Awaiting the first review</span>}
    </div>
    {review ? <>
      <div className="job-meter" role="progressbar" aria-label="Requirements confirmed" aria-valuemin={0} aria-valuemax={review.total} aria-valuenow={review.counts.pass} aria-valuetext={`${review.counts.pass} of ${review.total} requirements confirmed`}>
        <i style={{ width: `${review.confirmed_percent}%` }} />
      </div>
      <IndependentReview review={review} />
    </> : <p>The builder claims completion when it expects the reviewers to confirm the {progress.targetPercent}% weighted target; each completion or blocked claim starts a review.</p>}
    {!!progress.runtimeChecks.length && <ul className="requirement-runtime-checks" aria-label="Runtime checks">
      {progress.runtimeChecks.map(check => <li key={check.id} data-status={check.status}><span>{runtimeLabels[check.id] ?? humanize(check.id)}</span><strong>{humanize(check.status)}</strong></li>)}
    </ul>}
    {progress.contractAudit && <ContractAuditSummary audit={progress.contractAudit} />}
    {progress.warnings.map(warning => <p className="requirement-progress-warning" key={warning}>{warning}</p>)}
    <small className="requirement-progress-note">Fresh reviewers who never see the builder's notes grade every requirement from the official replay; the builder does not grade itself.</small>
  </section>
}

function IndependentReview({ review }: { review: IndependentReviewSummary }) {
  return <div className="requirement-independent-review" data-confirmed={review.confirmed}>
    <div><strong>Independent review</strong><small>Round {review.round} · fresh reviewers, official replay</small></div>
    <p>
      Confirmed <strong>{review.counts.pass} / {review.total}</strong> ({review.confirmed_percent}%)
      {review.weighted_confirmed_percent != null && <>{' · '}weighted <strong>{review.weighted_confirmed_percent}%</strong></>} (target {review.target_percent}%)
      {' · '}replay fidelity <strong>{review.fidelity_mean}/3</strong> (needs {review.min_fidelity})
      {' · '}<strong>{review.confirmed ? 'Completion confirmed' : 'Not confirmed'}</strong>
    </p>
    <div className="requirement-progress-counts">
      <span className="passed">Pass <strong>{review.counts.pass}</strong></span>
      <span className="partial">Partial <strong>{review.counts.partial}</strong></span>
      <span className="failed">Fail <strong>{review.counts.fail}</strong></span>
      {!!review.counts.blocked && <span className="failed">Blocked <strong>{review.counts.blocked}</strong></span>}
      {!!review.counts.missing && <span>Ungraded <strong>{review.counts.missing}</strong></span>}
    </div>
  </div>
}

// "flow.ride (needs flow.board at 97.5 s)": the prerequisite instance that did not happen.
function blockedLabel(id: string, blockers?: RequirementBlocker[]) {
  const cause = blockers?.[0]?.because?.[0] ?? blockers?.[0]
  return cause ? `${id} (needs ${cause.id}${cause.time != null ? ` at ${cause.time} s` : ''})` : id
}
