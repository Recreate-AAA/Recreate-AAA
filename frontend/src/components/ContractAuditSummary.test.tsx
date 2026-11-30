import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import type { BuildRequirementProgress, ContractAuditSummary as Summary } from '../types'
import { BuildRequirementProgress as Progress } from './BuildRequirementProgress'
import { ContractAuditSummary } from './ContractAuditSummary'

afterEach(cleanup)

const audit: Summary = {
  state: 'done', message: 'Contract audit: 170 clear, 48 weak, 3 not visible', reviewed: true,
  counts: { clear: 170, weak: 48, not_visible: 3, unreviewed: 0 },
  notVisible: ['visual.tbug.hair_color', 'visual.tbug.eye_color', 'ui.qh.ram_cost'], weak: 48, citesNoFrames: 4,
  fragile: [{ id: 'flow.objective_sequence', kind: 'exact_count_long_span' }], excludedFromGate: 3, attainability: 'measured',
  fidelity: { target: 1.4, explainedR2: 0.296, reason: 'The recorded inputs explain only 30% of the camera.' },
}

it('summarizes what the reviewers could see, what leaves the target and the replay pass mark', () => {
  render(<ContractAuditSummary audit={audit} />)
  expect(screen.getByText('Reviewers checked each row against its cited reference frames')).toBeVisible()
  expect(screen.getByText('Weak').parentElement).toHaveTextContent('Weak 48')
  expect(screen.getByText('Not visible').parentElement).toHaveTextContent('Not visible 3')
  expect(screen.getByText(/Informational, outside the completion target/)).toHaveTextContent('visual.tbug.hair_color, visual.tbug.eye_color')
  expect(screen.getByText(/Replay fidelity pass mark/)).toHaveTextContent('1.4/3 · inputs explain R² 0.30 of the camera')
  expect(screen.getByText('The recorded inputs explain only 30% of the camera.')).toBeVisible()
  expect(screen.getByText(/Needs exact alignment or counts/)).toHaveTextContent('flow.objective_sequence')
})

it('shows the live step while the audit runs, and measurements alone without reviewers', () => {
  const running = { ...audit, state: 'reviewing', message: 'Contract audit: reviewers check whether the cited frames show each of 221 requirements', counts: null, notVisible: [], fragile: [], fidelity: null }
  render(<ContractAuditSummary audit={running} />)
  expect(screen.getByText(/reviewers check whether the cited frames show each of 221/)).toBeVisible()
  expect(screen.queryByText('Clear')).toBeNull()
  cleanup()
  render(<ContractAuditSummary audit={{ ...audit, state: 'checks_only', reviewed: false }} />)
  expect(screen.getByText('Measurements only, no reviewers')).toBeVisible()
  expect(screen.queryByText('Clear')).toBeNull()
})

it('tells the build page how many rows sit outside the target', () => {
  const progress: BuildRequirementProgress = {
    state: 'available', total: 218, passed: 150, partial: 50, failed: 10, pending: 8, percentage: 68.8, targetPercent: 90,
    requiredPassed: 197, targetSatisfied: false, updatedAt: null, runtimeChecks: [], runtimeSatisfied: false, warnings: [],
    informational: 3, contractAudit: audit,
  }
  render(<Progress progress={progress} />)
  expect(screen.getByText(/197 of 218 must pass/)).toHaveTextContent('3 informational rows are not visible in the reference and do not count.')
  expect(screen.getByLabelText('Contract audit')).toBeVisible()
})
