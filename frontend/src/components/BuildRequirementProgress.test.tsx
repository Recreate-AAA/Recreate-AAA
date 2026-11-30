import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import type { BuildRequirementProgress as Progress } from '../types'
import { BuildRequirementProgress } from './BuildRequirementProgress'

afterEach(cleanup)

const progress: Progress = {
  state: 'available', total: 242, passed: 120, partial: 20, failed: 2, pending: 100,
  percentage: 49.5, targetPercent: 95, requiredPassed: 230, targetSatisfied: false,
  updatedAt: '2026-09-07T15:00:00Z', warnings: [], runtimeSatisfied: false,
  runtimeChecks: [{ id: 'startup', status: 'passed' }, { id: 'main_flow', status: 'pending' }],
}

it('shows verified counts, target, timestamp and separate runtime checks', () => {
  render(<BuildRequirementProgress progress={progress} />)
  const bar = screen.getByRole('progressbar', { name: 'Requirements passed' })
  expect(bar).toHaveAttribute('aria-valuenow', '120')
  expect(bar).toHaveAttribute('aria-valuemax', '242')
  expect(screen.getByText('Target: 95% · 230 of 242 must pass.')).toBeVisible()
  expect(screen.getByText('Builder self-checks')).toBeVisible()
  expect(screen.getByText('Pending', { selector: '.requirement-progress-counts span' })).toHaveTextContent('100')
  expect(within(screen.getByRole('list', { name: 'Runtime checks' })).getByText('Main gameplay flow')).toBeVisible()
  expect(screen.getByText(/Last report:/).querySelector('time')).toHaveAttribute('dateTime', progress.updatedAt)
})

it('updates the same progress bar as new ledger counts arrive', () => {
  const view = render(<BuildRequirementProgress progress={progress} />)
  view.rerender(<BuildRequirementProgress progress={{ ...progress, passed: 121, pending: 99, percentage: 50 }} />)
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '121')
})

it('does not imply build completion when requirements reach 100% before runtime validation', () => {
  render(<BuildRequirementProgress progress={{ ...progress, passed: 242, pending: 0, partial: 0, failed: 0, percentage: 100, targetSatisfied: true }} />)
  expect(screen.getByText(/Requirement target reached; core runtime checks still need to pass/)).toBeVisible()
  expect(screen.queryByText(/Build complete/i)).not.toBeInTheDocument()
})

it('does not invent a progress percentage without readable checks', () => {
  const view = render(<BuildRequirementProgress />)
  expect(screen.getByText('Awaiting requirement checks')).toBeVisible()
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  view.rerender(<BuildRequirementProgress progress={{ ...progress, state: 'unavailable', passed: null, percentage: null, warnings: ['Waiting for a complete update.'] }} />)
  expect(screen.getByText('Report unavailable')).toBeVisible()
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  expect(screen.getByText('Waiting for a complete update.')).toBeVisible()
})

it('shows domain diagnostics as Builder counts with explicit unclassified requirements', () => {
  render(<BuildRequirementProgress progress={{ ...progress, total: 3, passed: 1, partial: 0, failed: 0, pending: 2, percentage: 33.3 }}
    taxonomyDiagnostics={{
      denominator: 'builder_canonical_requirement_ids', requirement_count: 3,
      annotated_requirement_count: 2, taxonomy_versions: ['gamedev-requirements-v1-draft'],
      invalid_requirement_ids: ['legacy.invalid'],
      domains: { controls: { total: 2, counts: { passed: 1, pending: 1 } } },
      unclassified: { total: 1, counts: { pending: 1 } },
      subdomains: {}, levels: {}, groups: {}, note: 'Diagnostic counts only.',
    }} />)
  fireEvent.click(screen.getByText(/Requirements by domain · 2 annotated · 1 unclassified/))
  const table = screen.getByRole('table', { name: 'Builder requirement states by primary domain' })
  expect(within(table).getByRole('rowheader', { name: 'Controls' }).parentElement).toHaveTextContent('Controls2100100')
  expect(within(table).getByRole('rowheader', { name: 'Unclassified' }).parentElement).toHaveTextContent('Unclassified1000100')
  expect(screen.getByText(/Invalid labels on 1 requirements/)).toBeVisible()
  expect(screen.getByText(/No independent Judge/)).toBeVisible()
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuemax', '3')
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1')
})

it('shows the independent review next to the self-checks without hiding them', () => {
  render(<BuildRequirementProgress progress={{
    ...progress, passed: 214, pending: 0, percentage: 88.4, independentReview: {
      round: 1, created_at: '2026-10-21T23:30:00Z', confirmed: false, confirmed_percent: 61.2,
      fidelity_mean: 1.4, target_percent: 90, min_fidelity: 2, total: 242,
      counts: { pass: 148, partial: 70, fail: 20, missing: 4 },
    },
  }} />)
  expect(screen.getByText('Independent review')).toBeVisible()
  expect(screen.getByText('Not confirmed')).toBeVisible()
  expect(screen.getByText('148 / 242')).toBeVisible()
  expect(screen.getByText('Ungraded', { exact: false })).toHaveTextContent('4')
  expect(screen.getByRole('progressbar', { name: 'Requirements passed' })).toHaveAttribute('aria-valuenow', '214')
  expect(screen.getByText(/independent review grades the official replay/)).toBeVisible()
})


it('counts only passes whose prerequisites pass and shows the weighted share', () => {
  render(<BuildRequirementProgress progress={{
    ...progress, passed: 120, reportedPassed: 214, blockedByDependencies: 94, percentage: 49.5,
    blockedRequirementIds: ['flow.obj_talk_tbug', 'flow.ride', 'ui.a', 'ui.b', 'ui.c', 'ui.d'],
    weightedPercentage: 41.3,
    independentReview: {
      round: 2, created_at: '2026-10-21T23:30:00Z', confirmed: false, confirmed_percent: 52.8,
      weighted_confirmed_percent: 47.5, fidelity_mean: 1.15, target_percent: 90, min_fidelity: 2, total: 233,
      counts: { pass: 123, partial: 72, fail: 26, blocked: 12, missing: 0 },
    },
  }} />)
  expect(screen.getByText('Blocked by prerequisites', { exact: false, selector: '.requirement-progress-counts span' })).toHaveTextContent('94')
  expect(screen.getByText(/94 of 214 reported passes wait on a prerequisite that did not happen: flow\.obj_talk_tbug, flow\.ride, ui\.a, ui\.b, ui\.c…/)).toBeVisible()
  expect(screen.getByText(/Confirmed/, { selector: '.requirement-independent-review p' })).toHaveTextContent(
    'Confirmed 123 / 233 (52.8%) · weighted 47.5% (target 90%)')
  expect(screen.getByText('Blocked', { selector: '.requirement-independent-review span' })).toHaveTextContent('12')
})


it('names the prerequisite instance that keeps each blocked pass from counting', () => {
  render(<BuildRequirementProgress progress={{
    ...progress, passed: 1, reportedPassed: 3, blockedByDependencies: 2,
    blockedRequirementIds: ['flow.obj_talk_tbug', 'gameplay.xp_award'],
    blockedBy: {
      'flow.obj_talk_tbug': [{ id: 'flow.obj_enter_elevator', time: 97.5, verdict: 'fail' }],
      'gameplay.xp_award': [{ id: 'gameplay.door_opens', time: 344.5, verdict: 'blocked',
        because: [{ id: 'flow.obj_enter_elevator', time: 97.5, verdict: 'fail' }] }],
    },
  }} />)
  expect(screen.getByText(/2 of 3 reported passes wait on a prerequisite that did not happen: flow\.obj_talk_tbug \(needs flow\.obj_enter_elevator at 97\.5 s\), gameplay\.xp_award \(needs flow\.obj_enter_elevator at 97\.5 s\)\./)).toBeVisible()
})

it('scores a reviewed build by the independent review alone', () => {
  const reviewed: Progress = { ...progress, scoredBy: 'independent_review', passed: 0, pending: 242, percentage: 0 }
  const view = render(<BuildRequirementProgress progress={reviewed} />)
  expect(screen.getByText('Awaiting the first review')).toBeVisible()
  expect(screen.queryByText('Builder self-checks')).not.toBeInTheDocument()
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  expect(within(screen.getByRole('list', { name: 'Runtime checks' })).getByText('Startup')).toBeVisible()
  view.rerender(<BuildRequirementProgress progress={{ ...reviewed, independentReview: {
    round: 2, created_at: '2026-10-29T22:00:00Z', confirmed: false, confirmed_percent: 61.2, fidelity_mean: 1.6,
    target_percent: 85, min_fidelity: 1.4, counts: { pass: 148, partial: 60, fail: 34, missing: 0 }, total: 242,
  } }} />)
  const bar = screen.getByRole('progressbar', { name: 'Requirements confirmed' })
  expect(bar).toHaveAttribute('aria-valuenow', '148')
  expect(screen.getByText('Not confirmed')).toBeVisible()
})
