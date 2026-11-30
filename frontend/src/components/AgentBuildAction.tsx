import { DevelopmentInputEditor } from './DevelopmentInputEditor'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, ChevronRight, CircleAlert, Save, Square } from 'lucide-react'
import { api } from '../api'
import type { AgentBuild, BuildLimits, DevelopmentInputs } from '../types'
import { LoadingState, ErrorState } from '../components/feedback'
import { humanize } from '../utils'
import { BuildConversation } from './BuildConversation'
import { BuildProgressHistory } from './BuildProgressHistory'
import { builderFeaturesFromOptions, defaultFeatures, WorkflowFeatures, WorkflowFeatureSummary } from './WorkflowFeatures'
import { defaultTaskWorkflow, TaskWorkflow } from './TaskWorkflow'

/** The New Build Project draft a task's Build page reopens after a reload. */
export const buildDraftStorageKey = (taskId: string) => `gamedevbench.buildDraft.${taskId}`

// There is no harness here: Build, Continue and Stop send the request to the agent of the conversation that opened
// this page, which does the build itself; the page shows what it has done.
const DEFAULT_LIMITS: BuildLimits = { completion_threshold_percent: 100, timeout_seconds: 1800 }

export default function AgentBuildAction({ taskId, blocked, onChange, initialDevelopmentDraft, initialRunId, useDevelopmentInputs: packageInputs = false, footage }: { taskId: string; blocked: boolean; onChange: () => void; initialDevelopmentDraft?: string; initialRunId?: string; useDevelopmentInputs?: boolean; footage?: string[] }) {
  // Footage-based tasks choose their Build path through the task workflow; a retained draft keeps the package.
  const [workflow, setWorkflow] = useState<string[]>(() => footage?.length ? (initialDevelopmentDraft ? footage : defaultTaskWorkflow(footage)) : [])
  const useDevelopmentInputs = footage?.length ? !workflow.includes('task_inputs') : packageInputs
  const onChangeRef = useRef(onChange)
  onChangeRef.current = onChange
  const [developmentDraft, setDevelopmentDraft] = useState(initialDevelopmentDraft ?? '')
  const [developmentDirty, setDevelopmentDirty] = useState(false)
  const [developmentData, setDevelopmentData] = useState<DevelopmentInputs | null>(null)
  const inputState = useCallback((draft: string, dirty: boolean, data: DevelopmentInputs) => { setDevelopmentDraft(draft); setDevelopmentDirty(dirty); setDevelopmentData(data) }, [])
  const queryClient = useQueryClient()
  const builds = useQuery({ queryKey: ['agent-builds', taskId], queryFn: () => api.agentBuilds(taskId) })
  const prompt = useQuery({ queryKey: ['agent-prompt', taskId], queryFn: () => api.agentPrompt(taskId), enabled: !useDevelopmentInputs })
  const [promptText, setPromptText] = useState('')
  const [selectedJobId, setSelectedJobId] = useState('new')
  const [selectionInitialized, setSelectionInitialized] = useState(false)
  const [autoplayDemo, setAutoplayDemo] = useState(false)
  const [features, setFeatures] = useState<string[]>(() => defaultFeatures('builder'))
  const [liveJob, setLiveJob] = useState<AgentBuild | null>(null)
  const [limitsDraft, setLimitsDraft] = useState<{ key: string; value: BuildLimits } | null>(null)
  const selectedBuild = (liveJob?.jobId === selectedJobId ? liveJob : null) ?? builds.data?.find((item) => item.jobId === selectedJobId) ?? null
  const limitsKey = selectedJobId === 'new' ? 'new' : `${selectedJobId}:${selectedBuild?.buildRound}`
  const limits: BuildLimits = limitsDraft?.key === limitsKey ? limitsDraft.value : {
    ...DEFAULT_LIMITS,
    completion_threshold_percent: selectedBuild?.completionThresholdPercent ?? DEFAULT_LIMITS.completion_threshold_percent,
  }
  const changeLimits = (value: BuildLimits) => setLimitsDraft({ key: limitsKey, value })
  const loadedBuildOptions = useRef('')
  useEffect(() => {
    if (!developmentData || loadedBuildOptions.current === developmentData.draftId) return
    loadedBuildOptions.current = developmentData.draftId
    const saved = developmentData.buildOptions
    if (!saved) return
    if (saved.features) setFeatures(saved.features)
    if (saved.autoplay_demo !== undefined) setAutoplayDemo(saved.autoplay_demo)
    if (saved.completion_threshold_percent !== undefined) {
      setLimitsDraft({ key: 'new', value: { ...DEFAULT_LIMITS, completion_threshold_percent: saved.completion_threshold_percent } })
    }
  }, [developmentData])
  const limitsValid = Number.isInteger(limits.completion_threshold_percent) && limits.completion_threshold_percent >= 1 && limits.completion_threshold_percent <= 100
  const retainJob = (job: AgentBuild) => {
    setLiveJob(job)
    queryClient.setQueryData(['agent-build', taskId, job.jobId], job)
  }
  useEffect(() => { if (prompt.data) setPromptText(prompt.data?.prompt) }, [prompt.data])
  useEffect(() => {
    if (!builds.data || selectionInitialized) return
    setSelectionInitialized(true)
    const retained = builds.data.find(item => item.runId === initialRunId)
    if (retained) { setSelectedJobId(retained.jobId); setLiveJob(retained) }
    else if (builds.data.length && !initialDevelopmentDraft && !useDevelopmentInputs) {
      setSelectedJobId(builds.data[0].jobId)
      setLiveJob(builds.data[0])
    }
  }, [builds.data, selectionInitialized])
  const instructions = useQuery({
    queryKey: ['harness-prompt', taskId, autoplayDemo, limits.completion_threshold_percent],
    queryFn: () => api.harnessPrompt(taskId, true, autoplayDemo, 1, limits.completion_threshold_percent),
    enabled: !useDevelopmentInputs && selectedJobId === 'new' && Boolean(prompt.data) && limitsValid,
  })
  const live = useQuery({
    queryKey: ['agent-build', taskId, selectedBuild?.jobId],
    queryFn: () => api.agentBuild(taskId, selectedBuild!.jobId),
    enabled: Boolean(selectedBuild && ['queued', 'running'].includes(selectedBuild.status)),
    refetchInterval: 2000,
  })
  useEffect(() => {
    if (!live.data) return
    setLiveJob(live.data)
    if (!['queued', 'running'].includes(live.data.status)) {
      queryClient.invalidateQueries({ queryKey: ['agent-builds', taskId] })
      queryClient.invalidateQueries({ queryKey: ['bootstrap'] })
      onChangeRef.current()
    }
  }, [live.data, queryClient, taskId])
  const savePrompt = useMutation({
    mutationFn: () => api.saveAgentPrompt(taskId, promptText),
    onSuccess: (data) => queryClient.setQueryData(['agent-prompt', taskId], data),
  })
  const start = useMutation({
    mutationFn: () => api.startAgentBuild(taskId, {
      ...(useDevelopmentInputs ? { development_draft: developmentDraft } : {}),
      autoplay_demo: autoplayDemo,
      features,
      ...limits,
    }),
    onSuccess: (job) => { setLiveJob(job); setSelectedJobId(job.jobId); queryClient.invalidateQueries({ queryKey: ['agent-builds', taskId] }) },
  })
  const continueBuild = useMutation({
    mutationFn: () => api.continueAgentBuild(taskId, selectedBuild!.jobId, true, limits),
    onSuccess: retainJob,
  })
  const cancelBuild = useMutation({
    mutationFn: () => api.cancelAgentBuild(taskId, selectedBuild!.jobId),
    onSuccess: retainJob,
  })
  if (builds.isPending || (!useDevelopmentInputs && prompt.isPending)) return <LoadingState compact />
  if (builds.isError || (!useDevelopmentInputs && prompt.isError)) {
    const error = (builds.error || prompt.error) as Error
    return <ErrorState error={error} onRetry={() => { builds.refetch(); prompt.refetch() }} compact />
  }
  const job = live.data ?? selectedBuild
  return <div className="agent-console">
    <div className="build-project-bar">
      <div><Bot size={18} /><span><strong>Builds</strong><small>Your agent builds; each build keeps its game and its notes.</small></span></div>
      <select aria-label="Build project" value={selectedJobId} onChange={(event) => { setSelectedJobId(event.target.value); setLiveJob(null) }}>
        <option value="new">New Build Project</option>
        {builds.data.map((item) => <option value={item.jobId} key={item.jobId}>{item.displayName || item.buildId} · round {item.buildRound} · {humanize(item.status)}</option>)}
      </select>
    </div>
    {selectedJobId === 'new' ? <>
      {blocked && <div className="blocked-callout"><CircleAlert size={18} /><span>Complete the preceding evidence stages before starting a new build. You can prepare the prompt now.</span></div>}
      {footage?.length ? <TaskWorkflow stage="build" value={workflow} onChange={setWorkflow} disabled={start.isPending} /> : null}
      {useDevelopmentInputs && <DevelopmentInputEditor taskId={taskId} draftId={initialDevelopmentDraft} onState={inputState} rememberAs={buildDraftStorageKey(taskId)} />}
      {!useDevelopmentInputs && <><label className="prompt-editor"><span>Agent system prompt</span><textarea aria-label="Agent system prompt" value={promptText} onChange={(event) => setPromptText(event.target.value)} rows={8} /><small>Workspace, tool and public design instructions are appended for your agent.</small></label>
      <div className="prompt-actions"><span>{savePrompt.isSuccess && promptText === prompt.data?.prompt ? 'Prompt saved' : savePrompt.isError ? savePrompt.error.message : ''}</span><button className="button secondary compact" disabled={!promptText.trim() || promptText === prompt.data?.prompt || savePrompt.isPending} onClick={() => savePrompt.mutate()}><Save size={15} />{savePrompt.isPending ? 'Saving…' : 'Save prompt'}</button></div>
      </>}
      <BuildLimitsFields value={limits} onChange={changeLimits} disabled={start.isPending} />
      <label className="goal-toggle"><input type="checkbox" checked={autoplayDemo} onChange={(event) => setAutoplayDemo(event.target.checked)} /><span><strong>Autoplay demo</strong><small>Let the finished game reenact player actions from the reference. Off keeps core decisions player-controlled.</small></span></label>
      <WorkflowFeatures stage="builder" value={features} onChange={setFeatures} disabled={start.isPending} />

      {!useDevelopmentInputs && <details className="harness-prompt-preview"><summary>Build instructions your agent gets</summary>{instructions.isPending ? <LoadingState compact /> : instructions.isError ? <div className="inline-error">{instructions.error.message}</div> : <pre>{instructions.data?.prompt}</pre>}</details>}
      {start.isError && <div className="inline-error">{start.error.message}</div>}
      <button className="button primary" disabled={blocked || (useDevelopmentInputs && (!developmentDraft || developmentDirty)) || !limitsValid || start.isPending || (!useDevelopmentInputs && !promptText.trim())} onClick={() => start.mutate()}>{start.isPending ? 'Sending…' : 'Send the build to your agent'}<ChevronRight size={17} /></button>
    </> : job && <AgentBuildProject job={job} limits={limits} onLimits={changeLimits} limitsValid={limitsValid}
      onContinue={() => continueBuild.mutate()} onCancel={() => cancelBuild.mutate()} pending={continueBuild.isPending || cancelBuild.isPending} />}
    {[continueBuild.error, cancelBuild.error].filter(Boolean).map((error, index) => <p className="inline-error" role="alert" key={index}>{error!.message}</p>)}
  </div>
}

function BuildLimitsFields({ value, onChange, disabled = false, running = false }: { value: BuildLimits; onChange: (value: BuildLimits) => void; disabled?: boolean; running?: boolean }) {
  return <fieldset className="build-limits" disabled={disabled}>
    <legend>Build completion</legend>
    <div className="harness-grid">
      <label><span>Requirement pass target (%)</span><input aria-label="Requirement pass target (%)" type="number" min={1} max={100} step={1} value={value.completion_threshold_percent || ''} onChange={event => onChange({ ...value, completion_threshold_percent: Number(event.target.value) })} /></label>
    </div>
    <p>Your agent works until its checked requirements reach this target, and checks the build itself before it says it is done.</p>
    {running && <small>Stop the build to change this, then continue it.</small>}
  </fieldset>
}

function AgentBuildProject({ job, limits, onLimits, limitsValid, onContinue, onCancel, pending }: { job: AgentBuild; limits: BuildLimits; onLimits: (value: BuildLimits) => void; limitsValid: boolean; onContinue: () => void; onCancel: () => void; pending: boolean }) {
  const active = ['queued', 'running'].includes(job.status)
  const stopping = active && job.cancellationRequested
  const continuable = Boolean(job.runId) && !active
  const activity = useQuery({ queryKey: ['agent-build-activity', job.taskId, job.jobId, job.status], queryFn: () => api.agentBuildActivity(job.taskId, job.jobId), refetchInterval: active ? 2000 : false })
  return <div className="agent-project">
    <div className="agent-project-heading"><div><span className={`status-pill ${job.status}`}>{stopping ? 'Stopping' : job.status === 'queued' ? 'Waiting for your agent' : humanize(job.status)}</span><h3>{job.displayName || job.buildId}</h3></div><strong title="Starts at 1; each Continue adds a round. This is not a completion percentage.">Round {job.buildRound}</strong></div>
    <p>{job.message}</p>
    <BuildProgressHistory taskId={job.taskId} jobId={job.jobId} running={active} fallbackProgress={job.requirementProgress} />
    <div className="project-facts"><span><small>Run</small>{job.runId || 'Preparing'}</span><span><small>Playback</small>{job.autoplayDemo ? 'Autoplay demo' : 'Player controlled'}</span>
      <WorkflowFeatureSummary stage="builder" features={builderFeaturesFromOptions(job.harnessOptions)} /></div>
    {job.needsReview && <div className="blocked-callout"><CircleAlert size={18} /><span>{job.needsReview.message}</span></div>}
    {job.errors.slice(-2).map((error) => <div className="inline-error" key={error}>{error}</div>)}
    <BuildConversation key={job.jobId} log={activity.data?.conversation ?? activity.data?.log ?? ''} running={active} pending={activity.isPending} error={activity.error} onRefresh={() => activity.refetch()} />
    {continuable && <BuildLimitsFields value={limits} onChange={onLimits} disabled={pending} />}
    <div className="project-actions">{active && <button className="button secondary" disabled={pending || stopping} onClick={onCancel}><Square size={15} />{stopping ? 'Stopping…' : 'Ask your agent to stop'}</button>}{continuable && <button className="button primary" disabled={pending || !limitsValid} onClick={onContinue}>{pending ? 'Sending…' : 'Continue with your agent'}<ChevronRight size={17} /></button>}</div>
  </div>
}
