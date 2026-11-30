import type { BuildSelection } from './BuildWorkspace'
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Check, ChevronRight, Download, ExternalLink, FileText, FileVideo, FlaskConical, Gamepad2, History, Play, RotateCcw, Search, Square, Trash2 } from 'lucide-react'
import { api } from '../api'
import type { BuildHistoryItem, RunArtifact, RunDetail, RunSummary, TaskSummary } from '../types'
import { LoadingState, ErrorState } from '../components/feedback'
import { humanize, formatBytes } from '../utils'
import { Tabs } from '../components/Tabs'
import { GameFrame } from '../components/GameFrame'
import { DeleteConfirmation } from '../components/DeleteConfirmation'

type ExperimentTab = 'play' | 'results' | 'agent' | 'files'
type DeletionTarget = { kind: 'run'; taskId: string; runId: string; name: string } | { kind: 'history'; historyId: string; name: string }

const PLAYABLE_RUN_STATUSES = new Set(['agent_complete', 'complete', 'completed', 'evaluated', 'diagnostic_ready'])

function isPlayableRun(run: RunSummary) {
  return PLAYABLE_RUN_STATUSES.has(run.status)
}

export default function ExperimentsWorkspace({ tasks, onRecover, onOpenBuild }: { tasks: TaskSummary[]; onRecover: () => void; onOpenBuild: (selection: BuildSelection) => void }) {
  const [developmentError, setDevelopmentError] = useState('')
  const queryClient = useQueryClient()
  const runs = useQuery({ queryKey: ['runs'], queryFn: api.runs, refetchInterval: 5000 })
  const history = useQuery({ queryKey: ['build-history'], queryFn: api.buildHistory })
  const [view, setView] = useState<'playable' | 'history' | 'all'>('all')
  const [query, setQuery] = useState('')
  const [taskFilter, setTaskFilter] = useState('all')
  const [agentFilter, setAgentFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState('all')
  const [selectedKey, setSelectedKey] = useState('')
  const [selectedHistoryId, setSelectedHistoryId] = useState('')
  const [tab, setTab] = useState<ExperimentTab>('play')
  const [deletionTarget, setDeletionTarget] = useState<DeletionTarget | null>(null)
  const remove = useMutation({
    mutationFn: (target: DeletionTarget) => target.kind === 'run' ? api.deleteExperiment(target.taskId, target.runId) : api.deleteBuildHistory(target.historyId),
    onSuccess: async (_result, target) => {
      await queryClient.cancelQueries({ queryKey: target.kind === 'run' ? ['runs'] : ['build-history'] })
      if (target.kind === 'run') {
        await queryClient.cancelQueries({ queryKey: ['run', target.taskId, target.runId] })
        queryClient.setQueryData<RunSummary[]>(['runs'], (current = []) => current.filter((run) => run.taskId !== target.taskId || run.runId !== target.runId))
        queryClient.removeQueries({ queryKey: ['run', target.taskId, target.runId] })
        // The run's build conversation may be gone too. Build picks a conversation from the first list it gets,
        // so it must fetch a new list instead of reading the cached one.
        queryClient.removeQueries({ queryKey: ['agent-builds', target.taskId] })
        setSelectedKey('')
      } else {
        queryClient.setQueryData<BuildHistoryItem[]>(['build-history'], (current = []) => current.filter((item) => item.historyId !== target.historyId))
        setSelectedHistoryId('')
      }
      setDeletionTarget(null)
      await queryClient.invalidateQueries({ queryKey: ['bootstrap'] })
    },
  })
  const taskNames = useMemo(() => new Map(tasks.map((task) => [task.taskId, task.name])), [tasks])
  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return (runs.data ?? []).filter(run => view !== 'history' && (view === 'all' || isPlayableRun(run))
      && (taskFilter === 'all' || run.taskId === taskFilter)
      && (agentFilter === 'all' || run.agent === agentFilter)
      && (statusFilter === 'all' || run.status === statusFilter)
      && (!needle || `${run.displayName ?? ''} ${run.runId} ${run.taskId} ${taskNames.get(run.taskId) ?? ''} ${run.agent}`.toLowerCase().includes(needle)))
  }, [agentFilter, query, runs.data, statusFilter, taskFilter, taskNames, view])
  const historyVisible = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return (history.data ?? []).filter(item => !needle || `${item.name} ${item.repository} ${item.taskId}`.toLowerCase().includes(needle))
  }, [history.data, query])

  useEffect(() => {
    if (view === 'history') {
      setSelectedKey('')
      if (!historyVisible.some((item) => item.historyId === selectedHistoryId)) {
        setSelectedHistoryId(historyVisible[0]?.historyId ?? '')
      }
      return
    }
    setSelectedHistoryId('')
    if (!visible.some((run) => `${run.taskId}\0${run.runId}` === selectedKey)) {
      const first = visible[0]
      setSelectedKey(first ? `${first.taskId}\0${first.runId}` : '')
    }
  }, [historyVisible, selectedHistoryId, selectedKey, view, visible])

  const [selectedTaskId = '', selectedRunId = ''] = selectedKey.split('\0')
  const detail = useQuery({
    queryKey: ['run', selectedTaskId, selectedRunId],
    queryFn: () => api.run(selectedTaskId, selectedRunId),
    enabled: Boolean(selectedTaskId && selectedRunId && view !== 'history'),
    refetchInterval: (state) => state.state.data?.play.active ? 8000 : false,
  })
  const { taskIds, agents, statuses, playableCount } = useMemo(() => {
    const taskIds = new Set<string>()
    const agents = new Set<string>()
    const statuses = new Set<string>()
    let playableCount = 0
    for (const run of runs.data ?? []) {
      taskIds.add(run.taskId)
      agents.add(run.agent)
      statuses.add(run.status)
      if (isPlayableRun(run)) playableCount++
    }
    return { taskIds: [...taskIds].sort(), agents: [...agents].sort(), statuses: [...statuses].sort(), playableCount }
  }, [runs.data])
  const historyCount = history.data?.length ?? 0
  const selectedHistory = history.data?.find((item) => item.historyId === selectedHistoryId)
  const selectedRun = visible.find((run) => run.taskId === selectedTaskId && run.runId === selectedRunId)
  const deletionBlocked = selectedRun && (new Set(['running', 'pending', 'queued', 'starting', 'evaluating', 'in_progress']).has(selectedRun.status) || detail.data?.play.active)

  if (runs.isPending || history.isPending) return <LoadingState />
  if (runs.isError || history.isError) return <ErrorState error={(runs.error || history.error) as Error} onRetry={() => { runs.refetch(); history.refetch() }} />


  return <>
    {!runs.data.length && !historyCount && <div className="quiet-empty"><h2>No built games yet</h2><p>Open Build to build a game.</p></div>}
    <div className="experiment-workspace">
    {deletionTarget && <DeleteConfirmation permanent title={`Delete “${deletionTarget.name}”?`} description={deletionTarget.kind === 'run' ? 'This experiment and its files will be deleted permanently and cannot be recovered. Its build conversation is deleted too, unless the conversation still holds another attempt. Its project and other attempts will remain available.' : 'This old record from the build history will be deleted permanently and cannot be recovered.'} confirmLabel="Delete experiment" pending={remove.isPending} error={remove.error} onCancel={() => setDeletionTarget(null)} onConfirm={() => remove.mutate(deletionTarget)} />}
    <aside className="experiment-index">
      <div className="experiment-index-head"><h1>Built games</h1><p>{playableCount} playable · {historyCount} need recovery · {runs.data.length} attempts</p></div>
      <div className="experiment-view-switch" role="group" aria-label="Experiment view">
        <button aria-pressed={view === 'playable'} className={view === 'playable' ? 'selected' : ''} onClick={() => setView('playable')}>Playable builds <span>{playableCount}</span></button>
        <button aria-pressed={view === 'history'} className={view === 'history' ? 'selected' : ''} onClick={() => setView('history')}>Build history <span>{historyCount}</span></button>
        <button aria-pressed={view === 'all'} className={view === 'all' ? 'selected' : ''} onClick={() => setView('all')}>All attempts <span>{runs.data.length}</span></button>
      </div>
      <label className="search-field"><Search size={15} /><span className="sr-only">Search built games</span><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search run, task, or agent" /></label>
      {view !== 'history' && <details className="filter-disclosure"><summary>Filters{[taskFilter, agentFilter, statusFilter].filter((value) => value !== 'all').length > 0 && <span>{[taskFilter, agentFilter, statusFilter].filter((value) => value !== 'all').length} active</span>}</summary><div className="experiment-filters">
        <label><span>Task</span><select value={taskFilter} onChange={(event) => setTaskFilter(event.target.value)}><option value="all">All tasks</option>{taskIds.map((taskId) => <option key={taskId} value={taskId}>{taskNames.get(taskId) ?? taskId}</option>)}</select></label>
        <label><span>Agent</span><select value={agentFilter} onChange={(event) => setAgentFilter(event.target.value)}><option value="all">All agents</option>{agents.map((agent) => <option key={agent}>{agent}</option>)}</select></label>
        <label><span>Status</span><select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}><option value="all">All states</option>{statuses.map((status) => <option key={status}>{humanize(status)}</option>)}</select></label>
        <button className="button ghost compact" onClick={() => { setTaskFilter('all'); setAgentFilter('all'); setStatusFilter('all') }}>Reset filters</button>
      </div></details>}
      <div className="experiment-list">{view === 'history' ? (historyVisible.length ? historyVisible.map((item) => (
        <button className={selectedHistoryId === item.historyId ? 'selected' : ''} onClick={() => setSelectedHistoryId(item.historyId)} key={item.historyId}>
          <span className="task-state recovery" />
          <span><strong>{item.name}</strong><small>Needs recovery · {item.repository}</small></span>
          <em>History</em>
        </button>
      )) : <div className="index-empty">No recoverable build history matches this search.</div>) : visible.length ? visible.map((run) => {
        const key = `${run.taskId}\0${run.runId}`
        return <button aria-label={`${run.displayName || taskNames.get(run.taskId) || run.taskId} ${humanize(run.status)} · ${run.agent} · ${run.runId}`} title={`${run.displayName || taskNames.get(run.taskId) || run.taskId} · ${run.runId}`} aria-current={selectedKey === key ? 'true' : undefined} className={selectedKey === key ? 'selected' : ''} onClick={() => { setSelectedKey(key); setTab('play') }} key={key}>
          <span className={`task-state ${isPlayableRun(run) && run.status !== 'diagnostic_ready' ? 'verified' : ''}`} />
          <span><strong>{run.displayName || taskNames.get(run.taskId) || run.taskId}</strong><small>{run.status === 'diagnostic_ready' ? '诊断版 · 可试玩' : isPlayableRun(run) ? 'Ready to play' : humanize(run.status)}</small><small className="run-version">{run.startedAt && Number.isFinite(Date.parse(run.startedAt)) ? new Date(run.startedAt).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : run.runId}</small></span>
          <em>{run.status === 'diagnostic_ready' ? '未评分' : run.status === 'agent_complete' ? 'Ready' : Math.round(run.score * 100)}</em>
        </button>
      }) : <div className="index-empty">{view === 'playable' ? 'No playable builds match these filters. Open all attempts to inspect unfinished runs.' : 'No attempts match these filters.'}</div>}</div>
    </aside>
    <section className="experiment-detail">
      {selectedRun && <div className="experiment-build-actions">
        <button className="button secondary compact" onClick={() => onOpenBuild({ taskId: selectedRun.taskId, runId: selectedRun.runId })}>Open selected build conversation</button>
        <button className="button secondary compact" onClick={async () => {
          try {
            const inputs = await api.newDevelopmentDraft(selectedRun.taskId, 'default', selectedRun.runId)
            setDevelopmentError('')
            onOpenBuild({ taskId: selectedRun.taskId, draftId: inputs.draftId })
          } catch (error) { setDevelopmentError(String(error)) }
        }}>Duplicate inputs from the selected experiment</button>
      </div>}
      {developmentError && <p className="inline-error">{developmentError}</p>}
      {(selectedHistory || selectedRun) && <div className="experiment-delete-actions"><button className="button ghost compact delete-project-button" disabled={Boolean(deletionBlocked)} title={deletionBlocked ? 'Stop the active build or game preview before deleting' : undefined} onClick={() => {
        remove.reset()
        if (selectedHistory) setDeletionTarget({ kind: 'history', historyId: selectedHistory.historyId, name: selectedHistory.name })
        else if (selectedRun) setDeletionTarget({ kind: 'run', taskId: selectedRun.taskId, runId: selectedRun.runId, name: selectedRun.displayName || selectedRun.runId })
      }}><Trash2 size={15} /> Delete experiment</button></div>}
      {selectedHistory ? <MissingBuildHistory item={selectedHistory} onRecover={onRecover} /> : <>
        {!selectedKey && <div className="quiet-empty page-empty"><Gamepad2 size={32} /><h2>Find your next playtest</h2><p>Choose another view or clear your filters to see saved builds.</p><button className="button secondary" onClick={() => { setQuery(''); setTaskFilter('all'); setAgentFilter('all'); setStatusFilter('all'); setView('all') }}>Show all attempts</button></div>}
        {selectedKey && detail.isPending && <LoadingState compact />}
        {detail.isError && <ErrorState compact error={detail.error} onRetry={() => detail.refetch()} />}
        {detail.data && <ExperimentDetail key={`${detail.data.taskId}-${detail.data.runId}`} run={detail.data} tab={tab} onTab={setTab} />}
      </>}
    </section>
  </div></>
}

function MissingBuildHistory({ item, onRecover }: { item: BuildHistoryItem; onRecover: () => void }) {
  return <div className="missing-build-detail">
    <header className="experiment-heading">
      <div><span className="eyebrow">Previous repository build</span><h1>{item.name}</h1><p>{item.repository}</p></div>
      <span className="status-pill recovery">Needs recovery</span>
    </header>
    <div className="missing-build-body">
      <History size={30} />
      <h2>The build record remains, but its playable files are missing.</h2>
      <p>{item.message} It cannot be previewed honestly until the repository build is run again.</p>
      <dl><div><dt>Repository</dt><dd>{item.repository}</dd></div><div><dt>Last recorded</dt><dd>{item.updatedAt ? new Date(item.updatedAt).toLocaleString() : 'Unknown'}</dd></div></dl>
      <button className="button primary" onClick={onRecover}><RotateCcw size={16} />Open Repo to Game</button>
    </div>
  </div>
}

function ExperimentDetail({ run, tab, onTab }: { run: RunDetail; tab: ExperimentTab; onTab: (tab: ExperimentTab) => void }) {
  const queryClient = useQueryClient()
  const play = useMutation({
    mutationFn: () => run.play.active ? api.stopRunPlay(run.taskId, run.runId) : api.startRunPlay(run.taskId, run.runId),
    onSuccess: (next) => queryClient.setQueryData(['run', run.taskId, run.runId], next),
  })
  const tabs: Array<{ id: ExperimentTab; label: string }> = [
    { id: 'play', label: 'Play' }, { id: 'results', label: 'Results' },
    { id: 'agent', label: 'Agent' }, { id: 'files', label: 'Files' },
  ]
  return <>
    <header className="experiment-heading">
      <div><span className="eyebrow">{run.runId}</span><h1>{run.displayName || run.taskName}</h1><p>{run.agent} · {humanize(run.mode)} runtime · {run.status === 'diagnostic_ready' ? '诊断版' : humanize(run.status)}</p>{run.notice && <p>{run.notice}</p>}</div>
      <div className="experiment-score"><strong>{run.status === 'diagnostic_ready' ? '未评分' : run.status === 'agent_complete' ? 'Ready' : Math.round(run.scores.overall * 100)}</strong><span>{run.status === 'diagnostic_ready' ? '可试玩' : run.status === 'agent_complete' ? 'playable build' : 'overall / 100'}</span></div>
    </header>
    <Tabs className="experiment-tabs" label="Experiment sections" panelId="experiment-content" items={tabs} value={tab} onChange={onTab} />
    <div className="experiment-tab-body" id="experiment-content" role="tabpanel" aria-label={tabs.find((item) => item.id === tab)?.label}>
      {tab === 'play' && <div className="play-panel">
        <div className="panel-label"><Gamepad2 size={18} /><span><strong>Playable build</strong><small>Local, read-only preview of this saved build</small></span><span className={`status-pill ${run.play.active ? 'in_progress' : run.play.status}`}>{humanize(run.play.status)}</span><button className={`button ${run.play.active ? 'secondary' : 'primary'}`} disabled={play.isPending} onClick={() => play.mutate()}>{run.play.active ? <Square size={15} /> : <Play size={15} />}{play.isPending ? 'Working…' : run.play.active ? 'Stop game' : run.play.error ? 'Retry preview' : 'Play preview'}</button></div>
        {run.play.active && run.play.viewerUrl ? <GameFrame key={run.play.viewerUrl} src={run.play.viewerUrl} title={`${run.taskName} candidate preview`} /> : <div className="candidate-gate preview-idle">{run.artifacts.find((item) => item.label === 'Candidate final frame') && <img className="preview-poster" src={run.artifacts.find((item) => item.label === 'Candidate final frame')!.url} alt="" />}<div className="preview-emblem"><Gamepad2 size={32} /></div><strong>{run.play.error ? 'Preview stopped' : 'Game is ready to play'}</strong><span>{run.play.error ? 'The previous preview process ended. Your retained build is safe and can be started again.' : 'Your saved build, ready for a hands-on playtest.'}</span></div>}
        <div className="play-actions"><span>{run.play.error ? run.play.error : 'Playing the preview does not change saved results.'}</span></div>
        {play.error && <p className="inline-error">{play.error.message}</p>}
      </div>}
      {tab === 'results' && <div className="experiment-results"><ExperimentMedia run={run} /><ExperimentScores run={run} /></div>}
      {tab === 'agent' && <ExperimentAgent run={run} />}
      {tab === 'files' && <ExperimentArtifacts artifacts={run.artifacts} />}
    </div>
  </>
}

function ExperimentMedia({ run }: { run: RunDetail }) {
  const recording = run.artifacts.find((item) => item.label === 'Candidate recording')
  const finalFrame = run.artifacts.find((item) => item.label === 'Candidate final frame')
  const checkpoints = run.artifacts.filter((item) => ['Early checkpoint', 'Middle checkpoint', 'Late checkpoint'].includes(item.label))
  return <div className="evidence-panel">
    {recording ? <><video controls preload="metadata" src={recording.url} /><p>Saved gameplay recording for this build.</p></> : finalFrame ? <img className="primary-evidence" src={finalFrame.url} alt="Candidate final frame" /> : <div className="candidate-gate"><FileVideo size={26} /><strong>No gameplay recording</strong><span>Scores and build details are still available below.</span></div>}
    {checkpoints.length > 0 && <><h3>Gameplay snapshots</h3><div className="checkpoint-grid">{checkpoints.map((item) => <figure key={item.artifactId}><img loading="lazy" src={item.url} alt={item.label} /><figcaption>{item.label}</figcaption></figure>)}</div></>}
  </div>
}

function ExperimentScores({ run }: { run: RunDetail }) {
  if (run.status === 'diagnostic_ready') return <div className="score-report"><h3>诊断版 · 未评分</h3><p>{run.notice}</p>{run.diagnostics.length > 0 && <ul className="diagnostic-list">{run.diagnostics.map((item, index) => <li key={index}>{item}</li>)}</ul>}</div>
  if (!run.tests.length && !run.trajectories.length && !Object.keys(run.scores.components).length) return <div className="score-report"><p>No legacy numeric evaluation is available. Case-based GameGym findings appear below.</p></div>
  return <div className="score-report">
    <div className="score-strip"><span><small>Overall</small><strong>{Math.round(run.scores.overall * 100)}</strong></span><span><small>Tests</small><strong>{Math.round(run.scores.tests * 100)}</strong></span><span><small>Trajectories</small><strong>{Math.round(run.scores.trajectories * 100)}</strong></span><span><small>Checks</small><strong className="count">{run.tests.length + run.trajectories.length}</strong></span></div>
    <div className="score-columns"><section><h3>Tests</h3><div className="result-list">{run.tests.length ? run.tests.map((item) => <div key={item.name}><Check className={item.passed ? 'pass-icon' : 'fail-icon'} size={18} /><span><strong>{item.name}</strong><small>{item.passed ? 'Passed' : 'Failed'} · weight {item.weight} · {item.durationSeconds.toFixed(1)}s</small></span></div>) : <p className="muted">No test results were retained.</p>}</div></section><section><h3>Trajectories</h3><div className="result-list">{run.trajectories.length ? run.trajectories.map((item) => <div key={item.name}><strong className="trajectory-score">{Math.round(item.score * 100)}</strong><span><strong>{item.name}</strong><small>Weight {item.weight}{Object.keys(item.metrics).length ? ` · ${Object.entries(item.metrics).map(([key, value]) => `${humanize(key)} ${Math.round(value * 100)}`).join(' · ')}` : ''}</small></span></div>) : <p className="muted">No trajectory results were retained.</p>}</div></section></div>
    {run.diagnostics.length > 0 && <section><h3>Diagnostics</h3><ul className="diagnostic-list">{run.diagnostics.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}</ul></section>}
  </div>
}

function ExperimentAgent({ run }: { run: RunDetail }) {
  const trajectory = run.artifacts.find((item) => item.label === 'Agent trajectory')
  return trajectory ? <TextArtifact artifact={trajectory} /> : <div className="candidate-gate"><Bot size={26} /><strong>No Agent log</strong><span>This build may have been produced outside the managed Agent workflow.</span></div>
}

function ExperimentArtifacts({ artifacts }: { artifacts: RunArtifact[] }) {
  const [selected, setSelected] = useState(artifacts.find((item) => item.kind === 'text')?.artifactId ?? '')
  const selectedArtifact = artifacts.find((item) => item.artifactId === selected)
  if (!artifacts.length) return <div className="candidate-gate"><FileText size={26} /><strong>No files available</strong><span>This build did not retain any browser-viewable files.</span></div>
  return <div className="artifact-browser"><div className="artifact-browser-list">{artifacts.map((item) => item.kind === 'text' ? <button className={selected === item.artifactId ? 'selected' : ''} key={item.artifactId} onClick={() => setSelected(item.artifactId)}><FileText size={17} /><span><strong>{item.label}</strong><small>{formatBytes(item.sizeBytes)} · text</small></span><ChevronRight size={15} /></button> : <a href={item.url} target="_blank" rel="noreferrer" key={item.artifactId}><Download size={17} /><span><strong>{item.label}</strong><small>{formatBytes(item.sizeBytes)} · {item.kind}</small></span><ExternalLink size={14} /></a>)}</div><div className="artifact-preview">{selectedArtifact ? <TextArtifact artifact={selectedArtifact} /> : <div className="candidate-gate"><FileText size={24} /><strong>Select a text artifact</strong><span>Media and binary artifacts open in a separate viewer.</span></div>}</div></div>
}

function TextArtifact({ artifact }: { artifact: RunArtifact }) {
  const content = useQuery({ queryKey: ['artifact-text', artifact.url], queryFn: ({ signal }) => api.artifactText(artifact.url, signal) })
  if (content.isPending) return <LoadingState compact />
  if (content.isError) return <ErrorState compact error={content.error} onRetry={() => content.refetch()} />
  return <div className="text-artifact"><header><FileText size={16} /><strong>{artifact.label}</strong><span>{formatBytes(artifact.sizeBytes)}</span></header><pre>{content.data?.slice(0, 200_000)}</pre></div>
}

