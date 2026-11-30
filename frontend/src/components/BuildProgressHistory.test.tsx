import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '../api'
import type {
  BuildProgressCapture as Capture, BuildProgressCheck as Check, BuildProgressHistoryResponse as History,
  BuildProgressSnapshot as Snapshot, BuildProgressSnapshotSummary as Summary, BuildRequirementProgress as Progress,
} from '../types'
import { BuildProgressHistory } from './BuildProgressHistory'
import * as progressIndex from './buildProgressIndex'

const base = '/api/tasks/game/agent-builds/job/progress'
const date = '2026-09-07T16:00:00Z'
const progress: Progress = {
  state: 'available', total: 6, passed: 1, partial: 1, failed: 1, pending: 3, percentage: 16.6,
  targetPercent: 100, requiredPassed: 6, targetSatisfied: false, runtimeSatisfied: false,
  runtimeChecks: [{ id: 'startup', status: 'passed' }, { id: 'main_flow', status: 'pending' }],
  updatedAt: date, warnings: [], freshPassed: 0, carriedPassed: 1, needsRecheck: 1, buildVersion: 'v2',
}
const check = (id: string, status: Check['status'], extra: Partial<Check> = {}): Check => ({
  requirement_id: id, status, reason: `Assessment for ${id}`, evidence: [], verified_version: 'v2',
  assessment: 'rechecked', updated_at: date, ...extra,
})
const capture = (id: string, label: string, version: string | null, extra: Partial<Capture> = {}): Capture => ({
  capture_id: id, label, media_id: `${id}-media`, build_version: version, origin: 'tool',
  captured_at: date, width: 1000, height: 500, path: 'mutable/current.png', ...extra,
})
const summary = ({ checks: _checks, instance_checks: _instances, runtime_checks: _runtime, captures: _captures, ...rest }: Snapshot): Summary => rest
let records: Record<string, Snapshot>
let history: History
let client: QueryClient
let listError: string | null
let detailError: string | null
let fetcher: ReturnType<typeof vi.fn>

beforeEach(() => {
  const oldArena = capture('old-arena', 'Arena', 'v1', { width: 800, height: 600 })
  const newArena = capture('new-arena', 'Arena', 'v2')
  const oldDetail = capture('old-detail', 'Boss detail', 'v1', { origin: 'agent_reported' })
  const newMenu = capture('new-menu', 'Menu', 'v2')
  const oldOnly = capture('old-only', 'Old scene', 'v1')
  const latest: Snapshot = {
    snapshot_id: 's3', build_version: 'v2', created_at: date, summary: 'Latest visual checks', progress,
    preview: newArena, capture_error: null, change: { passed: 1, regressed: 1 },
    checks: [
      check('r_visual', 'passed', { reason: 'Silhouette is retained; prior detail evidence carried forward.', assessment: 'carried_forward',
        evidence: [{ capture_id: newArena.capture_id, bbox: [100, 50, 400, 250] }, { capture_id: oldDetail.capture_id }] }),
      check('r_game', 'partial'), check('r_ui', 'failed'), check('r_unavailable', 'unavailable'), check('r_recheck', 'needs_recheck'),
    ],
    instance_checks: [check('boss-1', 'passed')], runtime_checks: [check('main_flow', 'pending')],
    // Registration is cumulative, even if an older image was registered later.
    captures: [newArena, oldDetail, newMenu, oldOnly, { ...oldArena, captured_at: '2026-09-07T16:05:00Z' }],
  }
  records = {
    s3: latest,
    s2: { ...latest, snapshot_id: 's2', build_version: 'v1', summary: 'Second v1 report', created_at: '2026-09-07T15:55:00Z',
      progress: { ...progress, buildVersion: 'v1' }, preview: oldArena, captures: [oldArena, oldOnly],
      checks: [check('r_visual', 'partial', { verified_version: 'v1', reason: 'Earlier assessment', evidence: [{ capture_id: oldArena.capture_id }] })],
      instance_checks: [check('boss-1', 'failed')], runtime_checks: [check('main_flow', 'failed')] },
    s1: { ...latest, snapshot_id: 's1', build_version: 'v1', summary: 'First v1 report', created_at: '2026-09-07T15:50:00Z',
      progress: { ...progress, passed: 0, percentage: 0, buildVersion: 'v1' }, preview: null, captures: [],
      checks: [check('r_visual', 'failed', { verified_version: 'v1' })] },
  }
  history = {
    snapshots: [summary(records.s3), summary(records.s2), summary(records.s1)], current_version: 'v2', latest_snapshot_id: 's3',
    requirements: [
      { id: 'r_visual', category: 'visual', attribute: 'Hero silhouette', acceptance: 'Match the reference silhouette.', evidence_refs: ['ref-1'], target_instance_ids: ['boss-1'] },
      { id: 'r_game', category: 'gameplay', attribute: 'Dodge control', acceptance: 'Dodge responds to input.', evidence_refs: [], target_instance_ids: [] },
      { id: 'r_ui', category: 'UI', attribute: 'Health bar', acceptance: 'Show remaining health.', evidence_refs: [], target_instance_ids: [] },
      { id: 'r_pending', category: 'visual', attribute: 'Lighting', acceptance: 'Match the lighting.', evidence_refs: [], target_instance_ids: [] },
      { id: 'r_unavailable', category: 'gameplay', attribute: 'Reference trace', acceptance: '', evidence_refs: [], target_instance_ids: [] },
      { id: 'r_recheck', category: 'visual', attribute: 'Boss model', acceptance: '', evidence_refs: [], target_instance_ids: [] },
    ],
    references: [{ id: 'ref-1', label: 'Reference silhouette', media_id: 'frozen-reference', width: 1920, height: 1080, timestamp_seconds: 0 }],
  }
  listError = null
  detailError = null
  fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url === base || url.endsWith('/progress')) return new Response(JSON.stringify(listError ? { detail: listError } : history), { status: listError ? 503 : 200 })
    const id = decodeURIComponent(url.split('/').at(-1)!)
    if (id === detailError) return new Response(JSON.stringify({ detail: 'Snapshot temporarily unavailable' }), { status: 503 })
    if (records[id]) return new Response(JSON.stringify(records[id]))
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', fetcher)
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
})

afterEach(() => {
  cleanup()
  client.clear()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function mount(props: Partial<React.ComponentProps<typeof BuildProgressHistory>> = {}) {
  const view = render(<QueryClientProvider client={client}><BuildProgressHistory taskId="game" jobId="job" running={false} {...props} /></QueryClientProvider>)
  return { ...view, update: (next: Partial<React.ComponentProps<typeof BuildProgressHistory>>) => view.rerender(
    <QueryClientProvider client={client}><BuildProgressHistory taskId="game" jobId="job" running={false} {...props} {...next} /></QueryClientProvider>,
  ) }
}
const selectedSnapshot = (id = 's3') => screen.findByRole('article', { name: `Snapshot ${id}` })

it('reuses an immutable snapshot index across checklist filtering and unrelated job updates', async () => {
  const buildRows = vi.spyOn(progressIndex, 'buildCheckRows')
  const view = mount()
  const selected = within(await selectedSnapshot())
  expect(buildRows).toHaveBeenCalledOnce()
  fireEvent.change(selected.getByLabelText('Search checklist'), { target: { value: 'silhouette' } })
  expect(selected.getByText('1 of 6 requirements shown')).toBeVisible()
  view.update({ fallbackProgress: { ...progress, warnings: ['Worker still active'] } })
  expect(buildRows).toHaveBeenCalledOnce()
  fireEvent.click(selected.getByRole('button', { name: 'Clear filters' }))
  expect(selected.getByText('6 of 6 requirements shown')).toBeVisible()
  expect(buildRows).toHaveBeenCalledOnce()
})

it('filters taxonomy axes and unclassified rows without changing the snapshot denominator', async () => {
  const entries = [
    { primary_domain: 'visuals.assets', level: 'structure' as const, requirement_group_id: 'player', secondary_domains: [] },
    { primary_domain: 'controls.movement', level: 'sequence' as const, requirement_group_id: 'player', secondary_domains: [] },
    { primary_domain: 'interface.hud', level: 'sequence' as const, requirement_group_id: 'hud', secondary_domains: ['resources.inventory'] },
  ]
  records.s3.requirements = history.requirements.map((row, index) => index < entries.length
    ? { ...row, taxonomy_version: 'gamedev-requirements-v1-draft', taxonomy: entries[index] } : row)
  mount()
  const selected = await selectedSnapshot()
  const view = within(selected)
  const checklist = within(view.getByRole('region', { name: 'Requirement checklist' }))
  expect(view.getByText(/3 annotated · 3 unclassified in this snapshot/)).toBeVisible()
  fireEvent.change(view.getByLabelText('Domain'), { target: { value: JSON.stringify('controls') } })
  fireEvent.change(view.getByLabelText('Behavior level'), { target: { value: JSON.stringify('sequence') } })
  fireEvent.change(view.getByLabelText('Requirement group'), { target: { value: JSON.stringify('player') } })
  expect(checklist.getAllByRole('button')).toHaveLength(1)
  fireEvent.click(checklist.getByRole('button', { name: /r_game/ }))
  expect(view.getByRole('region', { name: 'Check r_game details' })).toHaveTextContent('Primary domain: controls.movement')
  expect(view.getByRole('progressbar')).toHaveAttribute('aria-valuemax', '6')
  expect(view.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1')
  fireEvent.change(view.getByLabelText('Category'), { target: { value: 'visual' } })
  expect(checklist.queryAllByRole('button')).toHaveLength(0)
  fireEvent.click(view.getByRole('button', { name: 'Clear filters' }))
  fireEvent.change(view.getByLabelText('Domain'), { target: { value: 'null' } })
  expect(checklist.getAllByRole('button')).toHaveLength(3)
  expect(checklist.queryByRole('button', { name: /r_visual/ })).not.toBeInTheDocument()
  fireEvent.click(view.getByRole('button', { name: 'Clear filters' }))
  fireEvent.change(view.getByLabelText('Search checklist'), { target: { value: 'resources.inventory' } })
  expect(checklist.getAllByRole('button')).toHaveLength(1)
  expect(checklist.getByRole('button', { name: /r_ui/ })).toBeVisible()
})

it('uses saved taxonomy and does not borrow current labels for legacy snapshots', async () => {
  const labels = { primary_domain: 'visuals.assets', level: 'structure' as const,
    requirement_group_id: 'player', secondary_domains: [] }
  records.s3.requirements = history.requirements.map(row => ({ ...row, taxonomy: labels }))
  history.requirements = history.requirements.map(row => ({ ...row,
    taxonomy: { ...labels, primary_domain: 'resources.inventory' },
  }))
  mount()
  const selected = await selectedSnapshot()
  const domain = within(within(selected).getByLabelText('Domain'))
  expect(domain.getByRole('option', { name: 'Visuals' })).toBeInTheDocument()
  expect(domain.queryByRole('option', { name: 'Resources' })).not.toBeInTheDocument()
  chooseSnapshot('s2')
  const legacy = await selectedSnapshot('s2')
  expect(within(legacy).getByText(/0 annotated · 6 unclassified in this snapshot/)).toBeVisible()
  expect(within(within(legacy).getByLabelText('Domain')).queryByRole('option', { name: 'Resources' })).not.toBeInTheDocument()
})
const chooseSnapshot = (id: string) => fireEvent.click(within(screen.getByRole('navigation', { name: 'Progress snapshots' })).getByRole('button', { name: new RegExp(`^${id} `) }))
const refreshHistory = async () => {
  await act(async () => { await client.invalidateQueries({ queryKey: ['agent-build-progress'] }) })
}

it('shows all screenshots supplied for a report in order without adding cumulative older captures', async () => {
  const images = [capture('beginning', 'Beginning — arena', 'v2'), capture('middle', 'Middle — attack', 'v2'), capture('ending', 'Outcome — retry', 'v2')]
  records.s3.captures.push(...images)
  records.s3.report_capture_ids = images.map(image => image.capture_id)
  records.s3.preview = images[2]
  mount()
  const selected = await selectedSnapshot()
  const gallery = within(selected).getByRole('region', { name: 'Report screenshots' })
  expect(within(gallery).getAllByRole('img').map(image => image.getAttribute('alt'))).toEqual(images.map(image => `Report screenshot: ${image.label}`))
  expect(within(gallery).getAllByRole('link')).toHaveLength(3)
  expect(within(selected).queryByRole('img', { name: 'Snapshot preview: Outcome — retry' })).not.toBeInTheDocument()
  chooseSnapshot('s2')
  const previous = await selectedSnapshot('s2')
  expect(within(previous).queryByRole('region', { name: 'Report screenshots' })).not.toBeInTheDocument()
  expect(within(previous).getByRole('img', { name: 'Snapshot preview: Arena' })).toBeVisible()
})

it('loads latest_snapshot_id detail, groups versions and keeps runtime and instance counts separate', async () => {
  mount()
  const selected = await selectedSnapshot()
  expect(fetcher.mock.calls.some(([url]) => url === `${base}/s3`)).toBe(true)
  expect(history.snapshots[0]).not.toHaveProperty('checks')
  const timeline = within(screen.getByRole('navigation', { name: 'Progress snapshots' }))
  expect(timeline.getAllByRole('region').map(node => node.getAttribute('aria-label'))).toEqual(['Build version v2', 'Build version v1'])
  expect(within(timeline.getByRole('region', { name: 'Build version v1' })).getAllByRole('button')).toHaveLength(2)
  expect(within(selected).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1')
  expect(within(selected).getByRole('progressbar')).toHaveAttribute('aria-valuemax', '6')
  expect(within(selected).getByText('Rechecked passes')).toHaveTextContent('0')
  expect(within(selected).getByText('Carried passes')).toHaveTextContent('1')
  expect(within(selected).getByText('Needs recheck', { selector: '.bph-freshness span' })).toHaveTextContent('1')
  expect(within(selected).getByRole('list', { name: 'Runtime checks' })).toHaveTextContent('Main gameplay flowPending')
  const checklist = within(selected).getByRole('region', { name: 'Requirement checklist' })
  expect(within(checklist).getAllByRole('button')).toHaveLength(6)
  expect(checklist).not.toHaveTextContent('boss-1')
  fireEvent.click(within(selected).getByText(/Instance checks \(1\)/))
  const instances = within(selected).getByRole('region', { name: 'Instance checklist' })
  fireEvent.click(within(instances).getByRole('button', { name: /boss-1/ }))
  expect(within(instances).getByRole('region', { name: 'Check boss-1 details' })).toHaveTextContent('Assessment for boss-1')
  fireEvent.click(within(selected).getByText(/Runtime evidence \(1\)/))
  const runtime = within(selected).getByRole('region', { name: 'Runtime evidence checklist' })
  fireEvent.click(within(runtime).getByRole('button', { name: /main_flow/ }))
  expect(within(runtime).getByRole('region', { name: 'Check main_flow details' })).toHaveTextContent('Assessment for main_flow')
})

it('uses the authoritative latest ID even when it is not the first list entry', async () => {
  history.latest_snapshot_id = 's2'
  mount()
  await selectedSnapshot('s2')
  expect(fetcher.mock.calls.some(([url]) => url === `${base}/s3`)).toBe(false)
})

it('prefers the snapshot catalogue and frozen references over a newer live catalogue', async () => {
  records.s2.requirements = [{ ...history.requirements[0], attribute: 'Original hero', acceptance: 'Original acceptance', evidence_refs: ['original-ref'] }]
  records.s2.references = [{ id: 'original-ref', label: 'Original frame', media_id: 'original-frozen-media', timestamp_seconds: 12 }]
  mount()
  await selectedSnapshot()
  chooseSnapshot('s2')
  const selected = within(await selectedSnapshot('s2'))
  fireEvent.click(selected.getByRole('button', { name: /r_visual Original hero/ }))
  expect(selected.getByText('Original acceptance')).toBeVisible()
  expect(selected.getByRole('img', { name: 'Reference: Original frame' })).toHaveAttribute('src', `${base}/media/original-frozen-media`)
  expect(selected.queryByText('Match the reference silhouette.')).not.toBeInTheDocument()
  expect(selected.getByText('1 of 1 requirements shown')).toBeVisible()
})

it('respects explicitly empty snapshot catalogues without falling back to live references', async () => {
  records.s3.requirements = []
  records.s3.references = []
  mount()
  const selected = within(await selectedSnapshot())
  expect(selected.getByText('5 of 5 requirements shown')).toBeVisible()
  expect(selected.queryByRole('button', { name: /Hero silhouette/ })).not.toBeInTheDocument()
})

it('combines ID/name search with category and all six status filters', async () => {
  mount()
  const selected = await selectedSnapshot()
  const list = within(within(selected).getByRole('region', { name: 'Requirement checklist' }))
  fireEvent.change(screen.getByRole('searchbox', { name: 'Search checklist' }), { target: { value: ' HERO ' } })
  fireEvent.change(screen.getByRole('combobox', { name: 'Category' }), { target: { value: 'visual' } })
  fireEvent.change(screen.getByRole('combobox', { name: 'Status' }), { target: { value: 'passed' } })
  expect(list.getAllByRole('button')).toHaveLength(1)
  expect(list.getByRole('button')).toHaveTextContent('r_visual')
  fireEvent.change(screen.getByRole('combobox', { name: 'Category' }), { target: { value: 'UI' } })
  expect(list.getByText('No checks to show.')).toBeVisible()
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } })
  fireEvent.change(screen.getByRole('combobox', { name: 'Category' }), { target: { value: '' } })
  for (const [status, id] of [['passed', 'r_visual'], ['partial', 'r_game'], ['failed', 'r_ui'], ['pending', 'r_pending'], ['unavailable', 'r_unavailable'], ['needs_recheck', 'r_recheck']]) {
    fireEvent.change(screen.getByRole('combobox', { name: 'Status' }), { target: { value: status } })
    expect(list.getAllByRole('button')).toHaveLength(1)
    expect(list.getByRole('button')).toHaveTextContent(id)
  }
  fireEvent.change(screen.getByRole('combobox', { name: 'Status' }), { target: { value: '' } })
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'r_pending' } })
  fireEvent.click(list.getByRole('button'))
  expect(list.getByText('Not reported in this snapshot.')).toBeVisible()
})

it('opens only check-specific frozen evidence with bbox, references and a version filter', async () => {
  mount()
  await selectedSnapshot()
  expect(screen.queryByRole('img', { name: 'Evidence bounding box' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /r_visual Hero silhouette/ }))
  const detail = within(screen.getByRole('region', { name: 'Check r_visual details' }))
  expect(detail.getByText('Match the reference silhouette.')).toBeVisible()
  expect(detail.getByText('Target instances: boss-1')).toBeVisible()
  expect(detail.getByText(/Carried forward · prior-version evidence/)).toBeVisible()
  expect(detail.getByText(/Last verified version:/)).toHaveTextContent('v2')
  expect(detail.getAllByRole('button', { name: /View evidence/ })).toHaveLength(2)
  expect(detail.queryByRole('button', { name: /Menu|Old scene/ })).not.toBeInTheDocument()
  const overlay = detail.getByRole('img', { name: 'Evidence bounding box' })
  expect(overlay).toHaveAttribute('viewBox', '0 0 1000 500')
  expect(overlay.querySelector('rect')).toHaveAttribute('x', '100')
  expect(overlay.querySelector('rect')).toHaveAttribute('y', '50')
  expect(overlay.querySelector('rect')).toHaveAttribute('width', '300')
  expect(overlay.querySelector('rect')).toHaveAttribute('height', '200')
  expect(detail.getByRole('img', { name: 'Selected evidence: Arena' })).toHaveAttribute('src', `${base}/media/new-arena-media`)
  expect(detail.getByRole('img', { name: 'Reference: Reference silhouette' })).toHaveAttribute('src', `${base}/media/frozen-reference`)
  expect(detail.getByText(/Reference silhouette · 0s/)).toBeVisible()
  fireEvent.change(detail.getByRole('combobox', { name: 'Evidence version' }), { target: { value: JSON.stringify('v1') } })
  expect(detail.getAllByRole('button', { name: /View evidence/ })).toHaveLength(1)
  expect(detail.getByRole('img', { name: 'Selected evidence: Boss detail' })).toHaveAttribute('src', `${base}/media/old-detail-media`)
  expect(detail.getByText(/Stale version/)).toHaveTextContent('v1')
  expect(detail.queryByRole('img', { name: 'Evidence bounding box' })).not.toBeInTheDocument()
  expect(document.querySelector('img[src*="current.png"]')).toBeNull()
})

it('renders registered artifact IDs, uses natural dimensions for bbox and never loads an evidence path', async () => {
  records.s3.checks[0].evidence = [{ artifact_id: 'artifact one', bbox: [10, 20, 110, 120] }, { path: 'file:///private/current.png' }]
  mount()
  await selectedSnapshot()
  fireEvent.click(screen.getByRole('button', { name: /r_visual Hero silhouette/ }))
  const image = screen.getByRole('img', { name: 'Selected evidence artifact' })
  expect(image).toHaveAttribute('src', `${base}/media/artifact%20one`)
  Object.defineProperties(image, { naturalWidth: { value: 400 }, naturalHeight: { value: 200 } })
  fireEvent.load(image)
  expect(screen.getByRole('img', { name: 'Evidence bounding box' })).toHaveAttribute('viewBox', '0 0 400 200')
  expect(screen.getByText(/Evidence unavailable: file:/)).toBeVisible()
  expect(document.querySelector('img[src^="file:"]')).toBeNull()
  fireEvent.error(image)
  expect(screen.getByText('Image unavailable: Selected evidence artifact')).toBeVisible()
  expect(screen.getByRole('link', { name: 'Open evidence artifact' })).toHaveAttribute('href', `${base}/media/artifact%20one`)
})

it.each([
  { artifact_id: 'art-document.png', media_id: 'contenthash.json', image: false },
  { artifact_id: 'art-image.json', media_id: 'contenthash.png', image: true },
  { artifact_id: 'historical-contenthash.json', media_id: undefined, image: false },
  { artifact_id: 'historical-contenthash.png', media_id: undefined, image: true },
])('resolves media and detects its extension independently of registration identity: $artifact_id', async ({ artifact_id, media_id, image }) => {
  records.s3.checks[0].evidence = [{ artifact_id, media_id, path: 'mutable/wrong-extension.png' }]
  mount()
  await selectedSnapshot()
  fireEvent.click(screen.getByRole('button', { name: /r_visual Hero silhouette/ }))
  const detail = within(screen.getByRole('region', { name: 'Check r_visual details' }))
  const url = `${base}/media/${media_id ?? artifact_id}`
  expect(detail.getByRole('link', { name: 'Open evidence artifact' })).toHaveAttribute('href', url)
  if (image) expect(detail.getByRole('img', { name: 'Selected evidence artifact' })).toHaveAttribute('src', url)
  else {
    expect(detail.getByText('Saved verification document')).toBeVisible()
    expect(detail.queryByRole('img', { name: 'Selected evidence artifact' })).not.toBeInTheDocument()
    expect(detail.getByRole('button', { name: /View evidence/ }).querySelector('img')).toBeNull()
  }
})

it('compares only changed canonical IDs and same-label captures from each snapshot version', async () => {
  mount()
  await selectedSnapshot()
  fireEvent.change(screen.getByRole('combobox', { name: 'Compare with another snapshot' }), { target: { value: 's2' } })
  const comparison = within(await screen.findByRole('region', { name: 'Snapshot comparison' }))
  const table = within(comparison.getByRole('table', { name: 'Changed check statuses' }))
  expect(table.getByRole('row', { name: 'Requirement r_visual Partial Passed' })).toBeVisible()
  expect(table.getByRole('row', { name: 'Instance boss-1 Failed Passed' })).toBeVisible()
  expect(table.getByRole('row', { name: 'Runtime main_flow Failed Pending' })).toBeVisible()
  expect(table.getByRole('row', { name: 'Requirement r_game Not reported Partial' })).toBeVisible()
  const pair = within(comparison.getByRole('region', { name: 'Compare scene Arena' }))
  expect(pair.getByRole('img', { name: 'Comparison s2: Arena' })).toHaveAttribute('src', `${base}/media/old-arena-media`)
  expect(pair.getByRole('img', { name: 'Comparison s2: Arena' })).toHaveAttribute('width', '800')
  expect(pair.getByRole('img', { name: 'Selected s3: Arena' })).toHaveAttribute('src', `${base}/media/new-arena-media`)
  expect(pair.getByRole('img', { name: 'Selected s3: Arena' })).toHaveAttribute('width', '1000')
  expect(comparison.queryByRole('region', { name: /Compare scene (Menu|Old scene|Boss detail)/ })).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: 'Compare with another snapshot' }), { target: { value: 's1' } })
  expect(await screen.findByText('No images share a scene label; image comparison is unavailable.')).toBeVisible()
})

it('does not list unchanged statuses as changes', async () => {
  records.s2 = { ...records.s3, snapshot_id: 's2' }
  mount()
  await selectedSnapshot()
  fireEvent.change(screen.getByRole('combobox', { name: 'Compare with another snapshot' }), { target: { value: 's2' } })
  expect(await screen.findByText('No check statuses changed.')).toBeVisible()
  expect(screen.queryByRole('table', { name: 'Changed check statuses' })).not.toBeInTheDocument()
})

it('pins historical checks, images, filters and catalogue during live polling, then follows new progress on request', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  mount({ running: true })
  await selectedSnapshot()
  chooseSnapshot('s2')
  const selected = await selectedSnapshot('s2')
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Hero' } })
  fireEvent.click(screen.getByRole('button', { name: /r_visual Hero silhouette/ }))
  const originalImage = within(selected).getByRole('img', { name: 'Snapshot preview: Arena' })
  records.s4 = { ...records.s3, snapshot_id: 's4', summary: 'New report', build_version: 'v3' }
  history = { ...history, latest_snapshot_id: 's4', current_version: 'v3', snapshots: [summary(records.s4), ...history.snapshots],
    requirements: history.requirements.map(item => ({ ...item, attribute: 'New catalogue text', acceptance: 'New acceptance text' })) }
  const countBefore = fetcher.mock.calls.filter(([url]) => url === base).length
  await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
  await waitFor(() => expect(fetcher.mock.calls.filter(([url]) => url === base).length).toBeGreaterThan(countBefore))
  expect(await screen.findByText(/New progress available: s4/)).toBeVisible()
  expect(screen.getByRole('article', { name: 'Snapshot s2' })).toBe(selected)
  expect(within(selected).getByRole('img', { name: 'Snapshot preview: Arena' })).toBe(originalImage)
  expect(screen.getByRole('searchbox')).toHaveValue('Hero')
  expect(within(selected).getByText('Earlier assessment')).toBeVisible()
  expect(within(selected).getByText('Match the reference silhouette.')).toBeVisible()
  expect(fetcher.mock.calls.filter(([url]) => url === `${base}/s2`)).toHaveLength(1)
  expect(fetcher.mock.calls.some(([url]) => url === `${base}/s4`)).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: 'Follow latest' }))
  await selectedSnapshot('s4')
  expect(screen.getByRole('searchbox')).toHaveValue('')
})

it('automatically follows a new same-version snapshot and fetches once more when the worker stops', async () => {
  const view = mount({ running: true })
  await selectedSnapshot()
  records.s4 = { ...records.s3, snapshot_id: 's4', summary: 'Another batch' }
  history = { ...history, latest_snapshot_id: 's4', snapshots: [summary(records.s4), ...history.snapshots] }
  await refreshHistory()
  await selectedSnapshot('s4')
  records.s5 = { ...records.s4, snapshot_id: 's5', summary: 'Final report' }
  history = { ...history, latest_snapshot_id: 's5', snapshots: [summary(records.s5), ...history.snapshots] }
  view.update({ running: false })
  await selectedSnapshot('s5')
  expect(screen.getByText('Saved reports')).toBeVisible()
})

it('shows effective fallback counts for an unreported newer build and preserves historical passes', async () => {
  const view = mount({ fallbackProgress: progress })
  await selectedSnapshot()
  chooseSnapshot('s3')
  history = { ...history, current_version: 'v3' }
  await refreshHistory()
  // The service keeps the original report version but invalidates its passes.
  const effective: Progress = { ...progress, buildVersion: 'v2', unreportedVersion: true,
    passed: 0, percentage: 0, pending: 4, needsRecheck: 2, carriedPassed: 0 }
  view.update({ fallbackProgress: effective })
  const current = within(screen.getByRole('region', { name: 'Current build progress' }))
  expect(current.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0')
  expect(current.getByText(/Current version/)).toHaveTextContent('v3')
  expect(current.getByText('Needs recheck')).toHaveTextContent('2')
  const historical = within(screen.getByRole('article', { name: 'Snapshot s3' }))
  expect(historical.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1')
  expect(historical.getAllByText(/Stale version/)[0]).toHaveTextContent('v2')
  expect(screen.getByText(/Current build v3 is awaiting a progress report/)).toBeVisible()
  expect(historical.getByRole('img', { name: 'Snapshot preview: Arena' })).toHaveAttribute('src', `${base}/media/new-arena-media`)
})

it('does not reuse stale fallback counts while the effective current progress is still loading', async () => {
  history.current_version = 'v3'
  mount({ fallbackProgress: progress })
  await selectedSnapshot()
  const current = within(screen.getByRole('region', { name: 'Current build progress' }))
  expect(current.queryByRole('progressbar')).not.toBeInTheDocument()
  expect(current.getByText('Awaiting requirement checks')).toBeVisible()
})

it.each([null, 'v2'])('never claims a confirmed current snapshot or capture when the build version is %s and current version is unknown', async version => {
  records.s3.build_version = version
  records.s3.preview = { ...records.s3.preview!, build_version: version }
  history = { ...history, current_version: null, snapshots: [summary(records.s3)] }
  mount()
  const selected = within(await selectedSnapshot())
  expect(selected.getAllByText(/Version unconfirmed/)).toHaveLength(2)
  expect(selected.queryByText(/Current version|Stale version/)).not.toBeInTheDocument()
})

it('handles legacy empty snapshots and canonical-unavailable responses without inventing 100 percent', async () => {
  history = { snapshots: [], current_version: null, latest_snapshot_id: null, requirements: [], references: [] }
  const view = mount({ fallbackProgress: { ...progress, passed: 0, percentage: 0 } })
  expect(await screen.findByText(/Awaiting the Builder tool’s first progress report/)).toBeVisible()
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0')
  expect(fetcher.mock.calls.some(([url]) => String(url).startsWith(`${base}/`))).toBe(false)
  history = { ...history, error: 'Canonical requirement list unavailable' }
  await refreshHistory()
  view.update({ fallbackProgress: null })
  expect(await screen.findByRole('alert')).toHaveTextContent('Canonical requirement list unavailable')
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  expect(screen.queryByText(/100%/)).not.toBeInTheDocument()
})

it('reports unavailable history and allows a retry without dropping fallback progress', async () => {
  listError = 'History offline'
  mount({ fallbackProgress: progress })
  expect(await screen.findByRole('alert')).toHaveTextContent('History offline')
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1')
  listError = null
  fireEvent.click(screen.getByRole('button', { name: 'Refresh progress' }))
  await selectedSnapshot()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('retries detail and comparison errors without silently selecting a different snapshot', async () => {
  detailError = 's3'
  mount()
  expect(await screen.findByRole('alert')).toHaveTextContent('Snapshot s3 could not be loaded')
  expect(screen.queryByRole('article')).not.toBeInTheDocument()
  detailError = null
  fireEvent.click(screen.getByRole('button', { name: 'Retry snapshot' }))
  await selectedSnapshot()
  detailError = 's2'
  fireEvent.change(screen.getByRole('combobox', { name: 'Compare with another snapshot' }), { target: { value: 's2' } })
  expect(await screen.findByRole('alert')).toHaveTextContent('Comparison could not be loaded')
  expect(screen.getByRole('article', { name: 'Snapshot s3' })).toBeVisible()
  detailError = null
  fireEvent.click(screen.getByRole('button', { name: 'Retry comparison' }))
  expect(await screen.findByRole('region', { name: 'Snapshot comparison' })).toBeVisible()
})

it('preserves pinned detail when a poll returns an empty canonical-unavailable response', async () => {
  mount()
  await selectedSnapshot()
  chooseSnapshot('s2')
  const selected = await selectedSnapshot('s2')
  history = { snapshots: [], current_version: null, latest_snapshot_id: null, requirements: [], references: [], error: 'Canonical unavailable' }
  await refreshHistory()
  expect(await screen.findByRole('alert')).toHaveTextContent('Canonical unavailable')
  expect(screen.getByRole('article', { name: 'Snapshot s2' })).toBe(selected)
})

it('keeps history, current version and selected detail available with a list error string', async () => {
  mount()
  await selectedSnapshot()
  chooseSnapshot('s2')
  const selected = await selectedSnapshot('s2')
  history = { ...history, error: 'Current canonical catalogue unavailable' }
  await refreshHistory()
  expect(await screen.findByRole('alert')).toHaveTextContent('Current canonical catalogue unavailable')
  expect(screen.getByRole('article', { name: 'Snapshot s2' })).toBe(selected)
  expect(within(screen.getByRole('navigation', { name: 'Progress snapshots' })).getAllByRole('button')).toHaveLength(3)
  expect(within(selected).getAllByText(/Stale version/)[0]).toHaveTextContent('v1')
})

it('shows capture failure without substituting an earlier registered preview', async () => {
  records.s3.preview = null
  records.s3.capture_error = 'Browser capture timed out'
  mount()
  await selectedSnapshot()
  expect(screen.getByText('No preview saved for this snapshot.')).toBeVisible()
  expect(screen.getByRole('alert')).toHaveTextContent('Preview capture failed: Browser capture timed out')
  expect(screen.queryByRole('img', { name: /Snapshot preview:/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /r_visual Hero silhouette/ }))
  expect(screen.getByRole('img', { name: 'Selected evidence: Arena' })).toBeVisible()
})

it('keeps 100 percent requirements distinct from pending runtime completion', async () => {
  records.s3.progress = { ...progress, passed: 6, percentage: 100, targetSatisfied: true, runtimeSatisfied: false }
  mount()
  await selectedSnapshot()
  expect(screen.getByText(/Requirement target reached; core runtime checks still need to pass/)).toBeVisible()
  expect(screen.queryByText(/Build complete/i)).not.toBeInTheDocument()
})

it('resets selection when task or job changes, even when snapshot IDs repeat', async () => {
  const view = mount()
  await selectedSnapshot()
  chooseSnapshot('s1')
  await selectedSnapshot('s1')
  view.update({ taskId: 'other-game', jobId: 'other-job' })
  await selectedSnapshot('s3')
  expect(screen.getByText('Following latest report')).toBeVisible()
  expect(fetcher.mock.calls.some(([url]) => url === '/api/tasks/other-game/agent-builds/other-job/progress/s3')).toBe(true)
})

it('shows minutes without a report independently of the worker state', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-09-07T16:07:00Z'))
  mount({ running: true })
  await selectedSnapshot()
  expect(screen.getByText(/7 minutes without a check report/)).toBeVisible()
  expect(screen.getByText('Builder running · live updates')).toBeVisible()
})

it('encodes IDs in the read-only API helpers and preserves snake_case fields', async () => {
  const list = await api.agentBuildProgress('task /?', 'job #')
  const snapshot = await api.agentBuildProgressSnapshot('task /?', 'job #', 's3')
  expect(list.latest_snapshot_id).toBe('s3')
  expect(snapshot.checks[0].requirement_id).toBe('r_visual')
  expect(fetcher.mock.calls[0][0]).toBe('/api/tasks/task%20%2F%3F/agent-builds/job%20%23/progress')
  expect(fetcher.mock.calls[1][0]).toBe('/api/tasks/task%20%2F%3F/agent-builds/job%20%23/progress/s3')
  expect(api.agentBuildProgressMediaUrl('task /?', 'job #', 'image /?#')).toBe('/api/tasks/task%20%2F%3F/agent-builds/job%20%23/progress/media/image%20%2F%3F%23')
  expect(fetcher.mock.calls.every(([, options]) => options.method === undefined)).toBe(true)
})


it('shows expanded current requirements without rewriting the historical denominator', async () => {
  mount({ fallbackProgress: { ...progress, total: 8, requiredPassed: 8, pending: 5, percentage: 12.5, unreportedRequirements: true } })
  const old = await selectedSnapshot()
  expect(within(old).getByRole('progressbar').getAttribute('aria-valuemax')).toBe('6')
  const current = screen.getByRole('region', { name: 'Current build progress' })
  expect(within(current).getByRole('progressbar').getAttribute('aria-valuemax')).toBe('8')
  expect(screen.getByText(/User requirements expanded/)).toBeInTheDocument()
})

it('shows legacy checklist progress without promising versioned reports', async () => {
  history = { snapshots: [], latest_snapshot_id: null, current_version: null, requirements: [], references: [],
    reporting: 'legacy', notice: 'Legacy checklist reporting' }
  mount({ fallbackProgress: progress })
  expect(await screen.findByText('Legacy checklist reporting')).toBeVisible()
  expect(screen.getByText('Checklist counts appear when the agent reports them.')).toBeVisible()
  expect(screen.queryByText(/Awaiting the Builder tool/)).not.toBeInTheDocument()
})
