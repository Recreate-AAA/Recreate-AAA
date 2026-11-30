import type {
  BuildProgressCapture as Capture,
  BuildProgressCheck as Check,
  BuildProgressReference as Reference,
  BuildProgressRequirement as Requirement,
  BuildProgressSnapshot as Snapshot,
  BuildProgressSnapshotSummary as Summary,
} from '../types'

export type CheckRow = { id: string; requirement?: Requirement; check?: Check }

export function buildCheckRows(requirements: Requirement[], checks: Check[]): CheckRow[] {
  // The last check for a catalogue ID wins, matching the original Map lookup.
  const checksById = new Map(checks.map(check => [check.requirement_id, check]))
  const requirementIds = new Set<string>()
  const rows: CheckRow[] = requirements.map(requirement => {
    const id = requirement.id
    requirementIds.add(id)
    return { id, requirement, check: checksById.get(id) }
  })
  // Preserve report order and all uncatalogued checks, including duplicate IDs.
  for (const check of checks) if (!requirementIds.has(check.requirement_id)) rows.push({ id: check.requirement_id, check })
  return rows
}

export function groupSnapshots(snapshots: Summary[]) {
  const groups = new Map<string | null, Summary[]>()
  for (const snapshot of snapshots) {
    const group = groups.get(snapshot.build_version)
    if (group) group.push(snapshot)
    else groups.set(snapshot.build_version, [snapshot])
  }
  return groups
}

export function allCaptures(snapshot: Snapshot): Capture[] {
  return snapshot.preview && !snapshot.captures.some(capture => capture.capture_id === snapshot.preview!.capture_id)
    ? [...snapshot.captures, snapshot.preview] : snapshot.captures
}

/** Match Array.find's first occurrence without rescanning the full catalogue. */
function indexFirst<T>(items: T[], key: (item: T) => string): ReadonlyMap<string, T> {
  const index = new Map<string, T>()
  for (const item of items) {
    const id = key(item)
    if (!index.has(id)) index.set(id, item)
  }
  return index
}

export function indexSnapshotEvidence(snapshot: Snapshot, references: Reference[]) {
  const captures = allCaptures(snapshot)
  return {
    capturesById: indexFirst(captures, capture => capture.capture_id),
    capturesByMediaId: indexFirst(captures, capture => capture.media_id),
    referencesById: indexFirst(references, reference => reference.id),
  }
}

export type EvidenceIndex = ReturnType<typeof indexSnapshotEvidence>
