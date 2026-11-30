import { expect, it } from 'vitest'
import type {
  BuildProgressCapture as Capture, BuildProgressCheck as Check, BuildProgressRequirement as Requirement,
  BuildProgressSnapshot as Snapshot, BuildProgressSnapshotSummary as Summary,
} from '../types'
import { allCaptures, buildCheckRows, groupSnapshots, indexSnapshotEvidence, type CheckRow } from './buildProgressIndex'

const requirement = (id: string): Requirement => ({ id, attribute: id, category: 'visual', acceptance: 'Match the reference.', evidence_refs: [], target_instance_ids: [] })
const check = (id: string, reason = ''): Check => ({ requirement_id: id, status: 'passed', reason, evidence: [], verified_version: 'v1', assessment: 'rechecked', updated_at: '' })
const capture = (id: string, media = id): Capture => ({ capture_id: id, media_id: media, label: id, build_version: 'v1', origin: 'tool', captured_at: '', width: 100, height: 100 })

it('keeps catalogue order, pending requirements, last matching checks and every uncatalogued check', () => {
  const requirements = [requirement('second'), requirement('first'), requirement('pending')]
  const checks = [check('first', 'old'), check('orphan', 'one'), check('first', 'new'), check('orphan', 'two')]
  expect(buildCheckRows(requirements, checks)).toEqual([
    { id: 'second', requirement: requirements[0], check: undefined },
    { id: 'first', requirement: requirements[1], check: checks[2] },
    { id: 'pending', requirement: requirements[2], check: undefined },
    { id: 'orphan', check: checks[1] }, { id: 'orphan', check: checks[3] },
  ])
})

it('joins a 2,000-requirement report with linear ID reads and the exact previous rows', () => {
  let reads = 0
  const requirements = Array.from({ length: 2000 }, (_, index) => ({
    ...requirement(`r${index}`), get id() { reads++; return `r${index}` },
  }))
  const checks = requirements.map(row => check(row.id))
  reads = 0
  // Former catalogue join, retained here as an equivalence/performance baseline.
  const byId = new Map(checks.map(item => [item.requirement_id, item]))
  const previous: CheckRow[] = requirements.map(row => ({ id: row.id, requirement: row, check: byId.get(row.id) }))
  for (const item of checks) if (!requirements.some(row => row.id === item.requirement_id)) previous.push({ id: item.requirement_id, check: item })
  const previousReads = reads
  reads = 0
  const indexed = buildCheckRows(requirements, checks)
  const indexedReads = reads
  expect(indexed).toEqual(previous)
  expect(previousReads).toBe(2_005_000)
  expect(indexedReads).toBe(2_000)
})

it('retains first-seen version groups and report order without changing the source list', () => {
  const snapshots = ['v2', 'v1', 'v2', null, 'v1'].map((version, index) => Object.freeze({ build_version: version, snapshot_id: `s${index}` }) as Summary)
  const original = [...snapshots]
  const groups = groupSnapshots(snapshots)
  expect([...groups]).toEqual([
    ['v2', [snapshots[0], snapshots[2]]], ['v1', [snapshots[1], snapshots[4]]], [null, [snapshots[3]]],
  ])
  expect(snapshots).toEqual(original)
  expect(groups.get('v2')![0]).toBe(snapshots[0])
})

it('preserves first-match evidence lookup and preview fallback without copying media payloads', () => {
  const first = capture('same-id', 'shared-media')
  const duplicate = capture('same-id', 'other-media')
  const sharedMedia = capture('another-id', 'shared-media')
  const preview = capture('preview')
  const snapshot = { captures: [first, duplicate, sharedMedia], preview } as Snapshot
  const references = [{ id: 'ref', media_id: 'original', label: 'First' }, { id: 'ref', media_id: 'later', label: 'Second' }]
  const index = indexSnapshotEvidence(snapshot, references)
  expect(index.capturesById.get('same-id')).toBe(first)
  expect(index.capturesByMediaId.get('shared-media')).toBe(first)
  expect(index.capturesByMediaId.get('other-media')).toBe(duplicate)
  expect(index.capturesById.get('preview')).toBe(preview)
  expect(index.referencesById.get('ref')).toBe(references[0])
  expect(index.capturesById.get('missing')).toBeUndefined()
  expect(snapshot.captures).toHaveLength(3)
  expect(allCaptures({ ...snapshot, preview: duplicate })).toBe(snapshot.captures)
})

it('resolves 1,500 media references with one capture-index pass instead of repeated scans', () => {
  let reads = 0
  const captures = Array.from({ length: 1500 }, (_, index) => ({
    ...capture(`c${index}`), get media_id() { reads++; return `m${index}` },
  }))
  const ids = Array.from({ length: 1500 }, (_, index) => `m${index}`)
  const previous = ids.map(id => captures.find(item => item.media_id === id))
  const previousReads = reads
  reads = 0
  const index = indexSnapshotEvidence({ captures, preview: null } as Snapshot, [])
  const indexed = ids.map(id => index.capturesByMediaId.get(id))
  const indexedReads = reads
  expect(indexed).toEqual(previous)
  expect(previousReads).toBe(1_125_750)
  expect(indexedReads).toBe(1_500)
})
