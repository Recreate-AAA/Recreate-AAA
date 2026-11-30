import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api'
import type {
  BuildProgressCapture as Capture,
  BuildProgressCheck as Check,
  BuildProgressEvidence as Evidence,
  BuildProgressReference as Reference,
  BuildProgressRequirement as Requirement,
  BuildProgressSnapshot as Snapshot,
  BuildRequirementProgress as Progress,
} from '../types'
import { humanize } from '../utils'
import { BuildRequirementProgress } from './BuildRequirementProgress'
import { allCaptures, buildCheckRows, groupSnapshots, indexSnapshotEvidence, type CheckRow, type EvidenceIndex } from './buildProgressIndex'

type Props = { taskId: string; jobId: string; running: boolean; fallbackProgress?: Progress | null }
type MediaUrl = (id: string) => string
const statuses: Check['status'][] = ['passed', 'partial', 'failed', 'pending', 'unavailable', 'needs_recheck']
const statusLabel = (status: Check['status']) => status === 'needs_recheck' ? 'Needs recheck' : humanize(status)
const assessmentLabel = (assessment: Check['assessment']) => ({
  rechecked: 'Rechecked', carried_forward: 'Carried forward · prior-version evidence', legacy: 'Legacy · verification provenance unknown',
})[assessment]
const formatTime = (value: string) => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString() : value

function VersionBadge({ version, currentVersion }: { version: string | null; currentVersion: string | null }) {
  const state = version === null || currentVersion === null ? 'unknown' : version === currentVersion ? 'current' : 'stale'
  return <span className="bph-version" data-state={state} title={version ?? 'Version unconfirmed'}>
    {state === 'current' ? 'Current version' : state === 'stale' ? 'Stale version' : 'Version unconfirmed'}{version !== null && <> · <code>{version}</code></>}
  </span>
}

function Freshness({ progress }: { progress: Progress }) {
  return <div className="bph-freshness">
    {progress.freshPassed != null && <span>Rechecked passes <strong>{progress.freshPassed}</strong></span>}
    {progress.carriedPassed != null && <span>Carried passes <strong>{progress.carriedPassed}</strong></span>}
    {progress.needsRecheck != null && <span>Needs recheck <strong>{progress.needsRecheck}</strong></span>}
  </div>
}

function useSnapshot(taskId: string, jobId: string, snapshotId: string | null, requirements: Requirement[], references: Reference[]) {
  return useQuery({
    queryKey: ['agent-build-progress-snapshot', taskId, jobId, snapshotId],
    // Prefer the immutable catalogue stored with the report. Older snapshots use
    // the list catalogue captured on first load, unaffected by subsequent polling.
    queryFn: async () => {
      const snapshot = await api.agentBuildProgressSnapshot(taskId, jobId, snapshotId!)
      // A legacy snapshot without its own catalogue cannot establish historical
      // taxonomy. Keep its fallback prose, but do not borrow today's labels.
      return { snapshot, requirements: snapshot.requirements ?? requirements.map(({ taxonomy: _taxonomy, taxonomy_version: _version, taxonomy_issues: _issues, ...row }) => row), references: snapshot.references ?? references }
    },
    enabled: snapshotId !== null,
    staleTime: Infinity,
    retry: false,
  })
}

export function BuildProgressHistory(props: Props) {
  return <ProgressHistory key={JSON.stringify([props.taskId, props.jobId])} {...props} />
}

function ProgressHistory({ taskId, jobId, running, fallbackProgress }: Props) {
  const [pinnedId, setPinnedId] = useState<string | null>(null)
  const [compareId, setCompareId] = useState<string | null>(null)
  const [now, setNow] = useState(Date.now)
  const history = useQuery({
    // A worker state change also fetches the final report when polling stops.
    queryKey: ['agent-build-progress', taskId, jobId, running],
    queryFn: () => api.agentBuildProgress(taskId, jobId),
    placeholderData: previous => previous,
    refetchInterval: running ? 1500 : false,
    retry: false,
  })
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => setNow(Date.now()), 30_000)
    return () => window.clearInterval(timer)
  }, [running])
  const snapshots = history.data?.snapshots ?? []
  const requirements = history.data?.requirements ?? []
  const references = history.data?.references ?? []
  const currentVersion = history.data?.current_version ?? null
  const latestId = history.data?.latest_snapshot_id ?? null
  const selectedId = pinnedId ?? latestId
  const latest = snapshots.find(snapshot => snapshot.snapshot_id === latestId)
  const selected = useSnapshot(taskId, jobId, selectedId, requirements, references)
  const comparisonId = compareId === selectedId ? null : compareId
  const comparison = useSnapshot(taskId, jobId, comparisonId, requirements, references)
  const mediaUrl: MediaUrl = useCallback(id => api.agentBuildProgressMediaUrl(taskId, jobId, id), [taskId, jobId])
  const groups = useMemo(() => groupSnapshots(snapshots), [snapshots])
  const minutesSinceReport = latest ? Math.max(0, Math.floor((now - Date.parse(latest.created_at)) / 60_000)) : 0
  const unreportedVersion = Boolean(fallbackProgress?.unreportedVersion)
    || (currentVersion !== null && latest?.build_version !== currentVersion)
  const unreportedRequirements = Boolean(fallbackProgress?.unreportedRequirements)
  // The job's effective progress invalidates old passes before a new snapshot
  // exists. Never present a prior version's snapshot counts as current progress.
  const currentProgress = fallbackProgress && (fallbackProgress.unreportedVersion || unreportedRequirements
    || (currentVersion !== null && fallbackProgress.buildVersion === currentVersion)) ? fallbackProgress : undefined

  return <section className="build-progress-history" aria-label="Builder progress history">
    <header className="bph-heading">
      <div><h4>Builder progress</h4><span>{running ? 'Builder running · live updates' : 'Saved reports'}</span></div>
      <button type="button" className="button ghost compact" disabled={history.isFetching} onClick={() => history.refetch()}>Refresh progress</button>
    </header>
    {history.isError && <p className="bph-notice" role="alert">Progress history unavailable: {history.error.message}</p>}
    {!!references.length && <details className="bph-reference-library"><summary>Supplied references ({references.length})</summary>{references.map(reference => <figure key={reference.id}>{reference.kind === "video" ? <video controls preload="metadata" src={mediaUrl(reference.media_id)} /> : <MediaImage src={mediaUrl(reference.media_id)} alt={reference.label} width={reference.width} height={reference.height} />}<figcaption>{reference.label}</figcaption></figure>)}</details>}
    {history.data?.notice && <p className="bph-notice">{history.data.notice}</p>}
    {history.data?.error && <p className="bph-notice" role="alert">{history.data.error}</p>}
    {latest && <div className="bph-latest">
      <strong>Latest report · {latest.snapshot_id}{latest.progress.total != null && latest.progress.passed != null && <> · {latest.progress.passed} / {latest.progress.total} requirements passed</>}</strong>
      <VersionBadge version={latest.build_version} currentVersion={currentVersion} />
      <span>Last report: <time dateTime={latest.created_at}>{formatTime(latest.created_at)}</time></span>
      {running && minutesSinceReport >= 1 && <span>{minutesSinceReport} minutes without a check report. Builder activity is tracked separately.</span>}
    </div>}
    {unreportedVersion && <p className="bph-notice">Current build {currentVersion ?? 'version unconfirmed'} is awaiting a progress report. Earlier passes and previews do not verify this build.</p>}
    {unreportedRequirements && <p className="bph-notice">User requirements expanded. Earlier reports retain their original checklist; the added requirements are pending in current progress.</p>}
    {(unreportedVersion || unreportedRequirements) && selectedId && <section className="bph-current-progress" aria-label="Current build progress">
      <h4>Current build · awaiting report</h4>
      <VersionBadge version={currentVersion} currentVersion={currentVersion} />
      <BuildRequirementProgress progress={currentProgress} />
      {currentProgress && <Freshness progress={currentProgress} />}
    </section>}
    {!selectedId ? <>
      <BuildRequirementProgress progress={fallbackProgress} />
      {fallbackProgress && <div className="bph-fallback-freshness"><Freshness progress={fallbackProgress} /></div>}
      <p className="bph-notice">{history.isPending ? 'Loading progress history…' : history.data?.reporting === 'legacy' ? 'Checklist counts appear when the agent reports them.' : 'Awaiting the Builder tool’s first progress report. Legacy requirement counts are shown when available.'}</p>
    </> : <>
      <div className="bph-follow" aria-live="polite">
        <span>{pinnedId ? 'Viewing a fixed snapshot' : 'Following latest report'}{pinnedId && latestId && pinnedId !== latestId ? ` · New progress available: ${latestId}` : ''}</span>
        {pinnedId && <button type="button" className="button secondary compact" onClick={() => setPinnedId(null)}>Follow latest</button>}
      </div>
      <div className="bph-layout">
        <nav className="bph-timeline" aria-label="Progress snapshots">
          {[...groups].map(([version, items]) => <section key={JSON.stringify(version)} aria-label={`Build version ${version ?? 'unconfirmed'}`}>
            <h5><VersionBadge version={version} currentVersion={currentVersion} /></h5>
            <ol>{items.map(snapshot => <li key={snapshot.snapshot_id}>
              <button type="button" aria-pressed={selectedId === snapshot.snapshot_id} onClick={() => setPinnedId(snapshot.snapshot_id)}>
                <strong>{snapshot.snapshot_id}</strong><time dateTime={snapshot.created_at}>{formatTime(snapshot.created_at)}</time>
                <span>{snapshot.summary || 'Progress report'}</span>
                <small>+{snapshot.change.passed} passed · {snapshot.change.regressed} regressed</small>
              </button>
            </li>)}</ol>
          </section>)}
        </nav>
        <div className="bph-content">
          {selected.isPending && <p role="status">Loading snapshot {selectedId}…</p>}
          {selected.isError && <div className="bph-notice" role="alert">Snapshot {selectedId} could not be loaded: {selected.error.message} <button type="button" className="button secondary compact" onClick={() => selected.refetch()}>Retry snapshot</button></div>}
          {selected.data && <SnapshotView key={selectedId} {...selected.data} currentVersion={currentVersion} mediaUrl={mediaUrl} />}
          <label className="bph-compare-select">Compare with another snapshot
            <select value={comparisonId ?? ''} onChange={event => setCompareId(event.target.value || null)}>
              <option value="">No comparison</option>
              {snapshots.filter(snapshot => snapshot.snapshot_id !== selectedId).map(snapshot => <option key={snapshot.snapshot_id} value={snapshot.snapshot_id}>{snapshot.snapshot_id} · {snapshot.build_version ?? 'Version unconfirmed'} · {snapshot.summary}</option>)}
            </select>
          </label>
          {comparisonId && comparison.isPending && <p role="status">Loading comparison {comparisonId}…</p>}
          {comparisonId && comparison.isError && <div className="bph-notice" role="alert">Comparison could not be loaded: {comparison.error.message} <button type="button" className="button secondary compact" onClick={() => comparison.refetch()}>Retry comparison</button></div>}
          {comparisonId && selected.data && comparison.data && <SnapshotComparison selected={selected.data.snapshot} comparison={comparison.data.snapshot} mediaUrl={mediaUrl} currentVersion={currentVersion} />}
        </div>
      </div>
    </>}
  </section>
}

const SnapshotView = memo(function SnapshotView({ snapshot, requirements, references, currentVersion, mediaUrl }: {
  snapshot: Snapshot; requirements: Requirement[]; references: Reference[]; currentVersion: string | null; mediaUrl: MediaUrl
}) {
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('')
  const [status, setStatus] = useState('')
  const [domain, setDomain] = useState('')
  const [level, setLevel] = useState('')
  const [group, setGroup] = useState('')
  const rows = useMemo(() => buildCheckRows(requirements, snapshot.checks), [requirements, snapshot.checks])
  const facets = useMemo(() => ({
    categories: [...new Set(requirements.map(item => item.category))].sort(),
    domains: rows.map(primaryDomain), levels: rows.map(behaviorLevel), groups: rows.map(requirementGroup),
    unclassified: rows.filter(row => !row.requirement?.taxonomy).length,
  }), [requirements, rows])
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase()
    return rows.filter(row => (!category || row.requirement?.category === category)
      && (!status || (row.check?.status ?? 'pending') === status)
      && matches(primaryDomain(row), domain) && matches(behaviorLevel(row), level) && matches(requirementGroup(row), group)
      && (!needle || [row.id, row.requirement?.attribute, row.requirement?.acceptance, row.check?.reason,
        row.requirement?.taxonomy?.primary_domain, behaviorLevel(row), requirementGroup(row),
        ...(row.requirement?.taxonomy?.secondary_domains ?? [])].join(' ').toLowerCase().includes(needle)))
  }, [rows, search, category, status, domain, level, group])
  const evidenceIndex = useMemo(() => indexSnapshotEvidence(snapshot, references), [snapshot, references])
  const reportCaptures = useMemo(() => [...new Set(snapshot.report_capture_ids ?? [])]
    .map(id => evidenceIndex.capturesById.get(id))
    .filter((capture): capture is Capture => Boolean(capture)), [snapshot.report_capture_ids, evidenceIndex])
  const evidenceProps = { ...evidenceIndex, mediaUrl, currentVersion }
  return <article className="bph-snapshot" aria-label={`Snapshot ${snapshot.snapshot_id}`}>
    <header><h4>Snapshot {snapshot.snapshot_id}</h4><VersionBadge version={snapshot.build_version} currentVersion={currentVersion} />
      <time dateTime={snapshot.created_at}>{formatTime(snapshot.created_at)}</time></header>
    <p>{snapshot.summary || 'No summary supplied.'}</p>
    <BuildRequirementProgress progress={snapshot.progress} taxonomyDiagnostics={snapshot.taxonomy_diagnostics} />
    <Freshness progress={snapshot.progress} />
    {reportCaptures.length ? <section aria-label="Report screenshots">
      <h5>Report screenshots · {reportCaptures.length}</h5>
      <div className="bph-report-gallery">{reportCaptures.map(capture =>
        <CaptureFigure key={capture.capture_id} capture={capture} mediaUrl={mediaUrl} currentVersion={currentVersion} title="Report screenshot" />,
      )}</div>
    </section> : snapshot.preview ? <CaptureFigure capture={snapshot.preview} mediaUrl={mediaUrl} currentVersion={currentVersion} title="Snapshot preview" /> : <p className="bph-notice">No preview saved for this snapshot.</p>}
    {snapshot.capture_error && <p className="bph-notice" role="alert">Preview capture failed: {snapshot.capture_error}</p>}
    <div className="bph-filters">
      <label>Search checklist<input type="search" value={search} placeholder="ID, attribute, acceptance or reason" onChange={event => setSearch(event.target.value)} /></label>
      <label>Category<select value={category} onChange={event => setCategory(event.target.value)}><option value="">All categories</option>{facets.categories.map(value => <option key={value} value={value}>{value}</option>)}</select></label>
      <label>Status<select value={status} onChange={event => setStatus(event.target.value)}><option value="">All statuses</option>{statuses.map(value => <option key={value} value={value}>{statusLabel(value)}</option>)}</select></label>
      <TaxonomyFilter label="Domain" value={domain} setValue={setDomain} values={facets.domains} />
      <TaxonomyFilter label="Behavior level" value={level} setValue={setLevel} values={facets.levels} />
      <TaxonomyFilter label="Requirement group" value={group} setValue={setGroup} values={facets.groups} rawLabels />
      {(search || category || status || domain || level || group) && <button type="button" className="button ghost compact" onClick={() => {
        setSearch(''); setCategory(''); setStatus(''); setDomain(''); setLevel(''); setGroup('')
      }}>Clear filters</button>}
    </div>
    <p className="bph-count">{filtered.length} of {rows.length} requirements shown</p>
    <p className="bph-count">{rows.length - facets.unclassified} annotated · {facets.unclassified} unclassified in this snapshot. Filters do not change progress totals.</p>
    <CheckList label="Requirement checklist" rows={filtered} {...evidenceProps} />
    <details className="bph-separate"><summary>Instance checks ({snapshot.instance_checks.length}) · counted separately</summary>
      <CheckList label="Instance checklist" rows={snapshot.instance_checks.map(check => ({ id: check.requirement_id, check }))} {...evidenceProps} />
    </details>
    <details className="bph-separate"><summary>Runtime evidence ({snapshot.runtime_checks.length}) · separate from requirements</summary>
      <CheckList label="Runtime evidence checklist" rows={snapshot.runtime_checks.map(check => ({ id: check.requirement_id, check }))} {...evidenceProps} />
    </details>
  </article>
})

const primaryDomain = (row: CheckRow) => row.requirement?.taxonomy?.primary_domain.split('.')[0]
const behaviorLevel = (row: CheckRow) => row.requirement?.taxonomy?.level
const requirementGroup = (row: CheckRow) => row.requirement?.taxonomy?.requirement_group_id
const matches = (value: string | undefined, filter: string) => !filter || JSON.stringify(value ?? null) === filter
type EvidenceProps = EvidenceIndex & { mediaUrl: MediaUrl; currentVersion: string | null }

function TaxonomyFilter({ label, value, setValue, values, rawLabels = false }: {
  label: string; value: string; setValue: (value: string) => void; values: (string | undefined)[]; rawLabels?: boolean
}) {
  const options = useMemo(() => [...new Set(values.filter((item): item is string => Boolean(item)))].sort(), [values])
  return <label>{label}<select value={value} onChange={event => setValue(event.target.value)}>
    <option value="">All</option>
    {options.map(item => <option key={item} value={JSON.stringify(item)}>{rawLabels ? item : humanize(item)}</option>)}
    <option value="null">Unclassified</option>
  </select></label>
}

function CheckList({ label, rows, ...evidenceProps }: EvidenceProps & { label: string; rows: CheckRow[] }) {
  const [openedId, setOpenedId] = useState<string | null>(null)
  return <div className="bph-checklist" role="region" aria-label={label}>
    {!rows.length && <p>No checks to show.</p>}
    {rows.map(row => <div className="bph-check" key={row.id}>
      <button type="button" className="bph-check-button" aria-expanded={openedId === row.id} onClick={() => setOpenedId(openedId === row.id ? null : row.id)}>
        <span><strong>{row.id}</strong> {row.requirement?.attribute ?? humanize(row.id)}<small>{row.requirement?.category}</small>
          {row.requirement && <small>{row.requirement.taxonomy
            ? [row.requirement.taxonomy.primary_domain, humanize(row.requirement.taxonomy.level), row.requirement.taxonomy.requirement_group_id].join(' · ')
            : row.requirement.taxonomy_issues?.length ? 'Unclassified · invalid taxonomy' : 'Unclassified'}</small>}
        </span>
        <span className="bph-status" data-status={row.check?.status ?? 'pending'}>{statusLabel(row.check?.status ?? 'pending')}</span>
      </button>
      {openedId === row.id && <CheckDetail key={row.id} row={row} {...evidenceProps} />}
    </div>)}
  </div>
}

function CheckDetail({ row, capturesById, capturesByMediaId, referencesById, mediaUrl, currentVersion }: EvidenceProps & { row: CheckRow }) {
  const { requirement, check } = row
  return <section className="bph-check-detail" aria-label={`Check ${row.id} details`}>
    {requirement && <><h5>Acceptance</h5><p>{requirement.acceptance || 'No acceptance text supplied.'}</p>
      {requirement.taxonomy && <p>Primary domain: {requirement.taxonomy.primary_domain} · Behavior level: {humanize(requirement.taxonomy.level)} · Group: {requirement.taxonomy.requirement_group_id}
        {!!requirement.taxonomy.secondary_domains.length && <> · Related domains: {requirement.taxonomy.secondary_domains.join(', ')}</>}
      </p>}
      {requirement.taxonomy_issues?.map(issue => <p className="bph-notice" key={issue}>{issue}</p>)}
      {!!requirement.target_instance_ids.length && <p>Target instances: {requirement.target_instance_ids.join(', ')}</p>}</>}
    <h5>Builder assessment</h5><p>{check?.reason || 'Not reported in this snapshot.'}</p>
    {check && <>
      <p>{assessmentLabel(check.assessment)}</p>
      <p>Last verified version: <code>{check.verified_version ?? 'Unconfirmed'}</code> · <time dateTime={check.updated_at}>{formatTime(check.updated_at)}</time></p>
      <EvidenceGallery key={row.id} evidence={check.evidence} capturesById={capturesById} capturesByMediaId={capturesByMediaId} mediaUrl={mediaUrl} currentVersion={currentVersion} />
    </>}
    {!!requirement?.evidence_refs.length && <><h5>Original references</h5><div className="bph-reference-grid">
      {requirement.evidence_refs.map(id => {
        const reference = referencesById.get(id)
        return reference ? <figure key={id}>
          {reference.kind === "video" ? <video controls preload="metadata" src={mediaUrl(reference.media_id)} /> : <MediaImage src={mediaUrl(reference.media_id)} alt={`Reference: ${reference.label}`} width={reference.width} height={reference.height} />}
          <figcaption>{reference.label}{reference.timestamp_seconds != null && <> · {reference.timestamp_seconds}s</>}{reference.width && reference.height ? <> · {reference.width} × {reference.height}</> : null}</figcaption>
        </figure> : <p key={id}>Reference {id} unavailable.</p>
      })}
    </div></>}
  </section>
}

function EvidenceGallery({ evidence, capturesById, capturesByMediaId, mediaUrl, currentVersion }: Omit<EvidenceProps, 'referencesById'> & { evidence: Evidence[] }) {
  const [selectedIndex, setSelectedIndex] = useState(0)
  const [versionFilter, setVersionFilter] = useState('')
  const referencedItems = useMemo(() => evidence.map(item => {
    const artifactMediaId = item.media_id ?? item.artifact_id
    const capture = capturesById.get(item.capture_id!) ?? capturesByMediaId.get(artifactMediaId!)
    const mediaId = capture?.media_id ?? artifactMediaId
    // Extensionless historical IDs can still be images. Known document suffixes
    // belong to the media ID, not the artifact registration identity or path.
    const isImage = Boolean(capture) || !mediaId?.includes('.') || /\.(png|jpe?g|webp|gif|avif|bmp|svg)$/i.test(mediaId)
    return { evidence: item, capture, mediaId, isImage }
  }), [evidence, capturesById, capturesByMediaId])
  const versions = useMemo(() => [...new Set(referencedItems.map(item => item.capture?.build_version ?? null))], [referencedItems])
  const items = useMemo(() => referencedItems.filter(item => !versionFilter || JSON.stringify(item.capture?.build_version ?? null) === versionFilter), [referencedItems, versionFilter])
  const selected = items[selectedIndex]
  return <div className="bph-evidence">
    <h5>Evidence</h5>
    {!!referencedItems.length && <label>Evidence version<select value={versionFilter} onChange={event => { setVersionFilter(event.target.value); setSelectedIndex(0) }}>
      <option value="">All referenced versions</option>
      {versions.map(version => <option key={JSON.stringify(version)} value={JSON.stringify(version)}>{version ?? 'Version unconfirmed'}</option>)}
    </select></label>}
    {!items.length && <p>No evidence attached.</p>}
    <div className="bph-thumbnails" aria-label="Evidence thumbnails">
      {items.map((item, index) => item.mediaId ? <button type="button" key={index} aria-label={`View evidence ${index + 1}: ${item.capture?.label ?? 'Artifact'}`} aria-pressed={index === selectedIndex} onClick={() => setSelectedIndex(index)}>
        {item.isImage ? <img src={mediaUrl(item.mediaId)} alt="" loading="lazy" /> : <span>Verification document</span>}<span>{item.capture?.label ?? `Artifact ${index + 1}`}</span>
      </button> : <p key={index}>Evidence unavailable: {item.evidence.capture_id ?? item.evidence.path ?? 'no registered media ID'}.</p>)}
    </div>
    {selected?.mediaId && (selected.capture
      ? <CaptureFigure capture={selected.capture} bbox={selected.evidence.bbox} mediaUrl={mediaUrl} currentVersion={currentVersion} title="Selected evidence" />
      : <figure>{selected.isImage ? <MediaImage src={mediaUrl(selected.mediaId)} alt="Selected evidence artifact" bbox={selected.evidence.bbox} /> : <p>Saved verification document</p>}<figcaption>Registered artifact · capture version unconfirmed <a href={mediaUrl(selected.mediaId)} target="_blank" rel="noreferrer">Open evidence artifact</a></figcaption></figure>)}
  </div>
}

function CaptureFigure({ capture, bbox, mediaUrl, currentVersion, title }: {
  capture: Capture; bbox?: Evidence['bbox']; mediaUrl: MediaUrl; currentVersion: string | null; title: string
}) {
  return <figure className="bph-capture">
    <MediaImage src={mediaUrl(capture.media_id)} alt={`${title}: ${capture.label}`} width={capture.width} height={capture.height} bbox={bbox} />
    <figcaption><strong>{title} · {capture.label}</strong><VersionBadge version={capture.build_version} currentVersion={currentVersion} />
      <span>{capture.width} × {capture.height} · {humanize(capture.origin)} · Captured <time dateTime={capture.captured_at}>{formatTime(capture.captured_at)}</time></span></figcaption>
  </figure>
}

function MediaImage({ src, ...props }: { src: string; alt: string; width?: number; height?: number; bbox?: Evidence['bbox'] }) {
  return <ImageWithOverlay key={src} src={src} {...props} />
}

function ImageWithOverlay({ src, alt, width, height, bbox }: { src: string; alt: string; width?: number; height?: number; bbox?: Evidence['bbox'] }) {
  const [failed, setFailed] = useState(false)
  const [naturalSize, setNaturalSize] = useState<{ width: number; height: number } | null>(null)
  const w = naturalSize?.width || width || 0
  const h = naturalSize?.height || height || 0
  // Bounding boxes use original-image [left, top, right, bottom] coordinates.
  const box = bbox && bbox.every(Number.isFinite) && w > 0 && h > 0
    ? { left: Math.max(0, bbox[0]), top: Math.max(0, bbox[1]), right: Math.min(w, bbox[2]), bottom: Math.min(h, bbox[3]) } : null
  if (failed) return <p className="bph-notice">Image unavailable: {alt}</p>
  return <a className="bph-image" href={src} target="_blank" rel="noreferrer" aria-label={`Open original image: ${alt}`}>
    <img src={src} alt={alt} width={width && width > 0 ? width : undefined} height={height && height > 0 ? height : undefined} loading="lazy" onError={() => setFailed(true)} onLoad={event => setNaturalSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })} />
    {box && box.right > box.left && box.bottom > box.top && <svg className="bph-bbox" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img" aria-label="Evidence bounding box">
      <rect x={box.left} y={box.top} width={box.right - box.left} height={box.bottom - box.top} />
    </svg>}
  </a>
}

const SnapshotComparison = memo(function SnapshotComparison({ selected, comparison, mediaUrl, currentVersion }: { selected: Snapshot; comparison: Snapshot; mediaUrl: MediaUrl; currentVersion: string | null }) {
  const groups = [
    { label: 'Requirement', selected: selected.checks, comparison: comparison.checks },
    { label: 'Instance', selected: selected.instance_checks, comparison: comparison.instance_checks },
    { label: 'Runtime', selected: selected.runtime_checks, comparison: comparison.runtime_checks },
  ]
  const changes = groups.flatMap(group => {
    const before = new Map(group.comparison.map(check => [check.requirement_id, check.status]))
    const after = new Map(group.selected.map(check => [check.requirement_id, check.status]))
    return [...new Set([...before.keys(), ...after.keys()])].filter(id => before.get(id) !== after.get(id)).map(id => ({
      id, group: group.label, before: before.get(id), after: after.get(id),
    }))
  })
  const byLabel = (snapshot: Snapshot) => {
    const map = new Map<string, Capture>()
    for (const capture of allCaptures(snapshot)) {
      // Registration is cumulative; an older registered image is not a preview
      // of this snapshot's build, even when its scene label matches.
      if (capture.build_version !== snapshot.build_version) continue
      const existing = map.get(capture.label)
      if (capture.label.trim() && (!existing || Date.parse(capture.captured_at) > Date.parse(existing.captured_at))) map.set(capture.label, capture)
    }
    return map
  }
  const beforeImages = byLabel(comparison)
  const pairs = [...byLabel(selected)].flatMap(([label, capture]) => {
    const before = beforeImages.get(label)
    return before ? [{ label, before, after: capture }] : []
  })
  return <section className="bph-comparison" aria-label="Snapshot comparison">
    <h4>Comparison {comparison.snapshot_id} → Selected {selected.snapshot_id}</h4>
    <p>{changes.length} changed check statuses</p>
    {changes.length ? <div className="bph-table-scroll"><table><caption>Changed check statuses</caption><thead><tr><th>Kind</th><th>Check ID</th><th>{comparison.snapshot_id}</th><th>{selected.snapshot_id}</th></tr></thead><tbody>
      {changes.map(change => <tr key={`${change.group}:${change.id}`}><td>{change.group}</td><th scope="row">{change.id}</th><td>{change.before ? statusLabel(change.before) : 'Not reported'}</td><td>{change.after ? statusLabel(change.after) : 'Not reported'}</td></tr>)}
    </tbody></table></div> : <p>No check statuses changed.</p>}
    <h5>Images with matching scene labels</h5>
    <p>Most recent capture per shared label. Original dimensions are retained; matching labels do not imply a visual improvement.</p>
    {!pairs.length && <p>No images share a scene label; image comparison is unavailable.</p>}
    {pairs.map(pair => <section key={pair.label} aria-label={`Compare scene ${pair.label}`}><h5>{pair.label}</h5><div className="bph-image-pair">
      <CaptureFigure capture={pair.before} mediaUrl={mediaUrl} currentVersion={currentVersion} title={`Comparison ${comparison.snapshot_id}`} />
      <CaptureFigure capture={pair.after} mediaUrl={mediaUrl} currentVersion={currentVersion} title={`Selected ${selected.snapshot_id}`} />
    </div></section>)}
  </section>
})
