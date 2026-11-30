import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, Bot, Check, CircleAlert, ExternalLink, FileText, FileVideo, MonitorPlay, PackageCheck, Play, Plus, RotateCcw, Save, Scissors, ShieldCheck, Square, Trash2, Video } from 'lucide-react'
import { api } from '../api'
import type { Bootstrap, VideoCatalog, VideoAgentState, VideoProject, WikiResearchConfig } from '../types'
import { LoadingState, ErrorState } from '../components/feedback'
import { humanize, formatBytes } from '../utils'
import AgentBuildAction from '../components/AgentBuildAction'
import { DeleteConfirmation } from '../components/DeleteConfirmation'
import { VideoAgentLog } from '../components/VideoAgentLog'
import { ContractAuditSummary } from '../components/ContractAuditSummary'
import { defaultWikiResearchConfig, wikiResearchError, WikiResearchOptions, WikiResearchSummary } from '../components/WikiResearchOptions'
import { WorkflowFeatures, WorkflowFeatureSummary } from '../components/WorkflowFeatures'
import { defaultTaskWorkflow, TaskWorkflow } from '../components/TaskWorkflow'
import { RecordingSections, RecordingTask, RecordingTaskCreator } from './RecordingTasksWorkspace'

const SELECTED_PROJECT_KEY = 'gamedevbench.videoProject'

function restoredProjectId(): string | null {
  const requested = new URLSearchParams(window.location.search).get('project')
  if (requested) return requested
  try { return window.localStorage.getItem(SELECTED_PROJECT_KEY) } catch { return null }
}

type TaskEntry = { taskId: string; name: string; video: boolean }

/** Tasks that turn footage into a game playable on the web: one gameplay video, or recordings with input traces. */
export default function VideoWorkspace({ data, initialTaskId, onOpenTask, onBuild }: { data: Bootstrap; initialTaskId?: string | null; onOpenTask: (taskId: string) => void; onBuild: (taskId: string) => void }) {
  const queryClient = useQueryClient()
  const projects = useQuery({ queryKey: ['video-projects'], queryFn: api.videoProjects })
  const catalog = useQuery({ queryKey: ['video-catalog'], queryFn: api.videoCatalog })
  const [selectedId, setSelectedId] = useState<string | null>(() => initialTaskId || restoredProjectId())
  const [creating, setCreating] = useState(false)
  const entries = useMemo<TaskEntry[]>(() => [
    ...(projects.data ?? []).map((project) => ({ taskId: project.taskId, name: project.name, video: true })),
    ...data.tasks.filter((task) => task.sourceKind === 'recordings').map((task) => ({ taskId: task.taskId, name: task.name, video: false })),
  ], [projects.data, data.tasks])
  const selected = entries.find((entry) => entry.taskId === selectedId) ?? entries[0] ?? null
  useEffect(() => {
    if (!projects.data || (!selected && entries.length)) return
    const params = new URLSearchParams(window.location.search)
    if (selected) params.set('project', selected.taskId)
    else params.delete('project')
    const query = params.toString()
    window.history.replaceState(null, '', `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`)
    try {
      if (selected) window.localStorage.setItem(SELECTED_PROJECT_KEY, selected.taskId)
      else window.localStorage.removeItem(SELECTED_PROJECT_KEY)
    } catch { /* URL selection still works when browser storage is unavailable. */ }
  }, [projects.data, entries.length, selected])
  const retain = (project: VideoProject) => {
    queryClient.setQueryData<VideoProject[]>(['video-projects'], (current = []) => [
      project,
      ...current.filter((item) => item.taskId !== project.taskId),
    ])
    setSelectedId(project.taskId)
    setCreating(false)
    queryClient.invalidateQueries({ queryKey: ['bootstrap'] })
  }
  const removed = async (taskId: string) => {
    await queryClient.cancelQueries({ queryKey: ['video-projects'] })
    const remaining = (queryClient.getQueryData<VideoProject[]>(['video-projects']) ?? []).filter((item) => item.taskId !== taskId)
    queryClient.setQueryData(['video-projects'], remaining)
    queryClient.removeQueries({ predicate: (query) => query.queryKey.includes(taskId) })
    setSelectedId(remaining[0]?.taskId ?? null)
    setCreating(false)
    await queryClient.invalidateQueries({ queryKey: ['bootstrap'] })
    await queryClient.invalidateQueries({ queryKey: ['build-history'] })
  }

  if (projects.isPending || catalog.isPending) return <LoadingState />
  if (projects.isError) return <ErrorState error={projects.error} onRetry={() => projects.refetch()} />
  if (catalog.isError) return <ErrorState error={catalog.error} onRetry={() => catalog.refetch()} />
  if (!entries.length || creating || !selected) {
    return (
      <TaskCreator
        catalog={catalog.data}
        savedProjectCount={data.counts.videoProjects}
        onVideoCreated={retain}
        onRecordingCreated={(taskId) => { setSelectedId(taskId); setCreating(false) }}
        onCancel={entries.length ? () => setCreating(false) : undefined}
      />
    )
  }
  const switcher = <TaskSwitcher entries={entries} value={selected.taskId} onChange={setSelectedId} />
  if (!selected.video) {
    const task = data.tasks.find((item) => item.taskId === selected.taskId)!
    return <RecordingTask key={task.taskId} task={task} onBuild={onBuild} switcher={switcher} onNew={() => setCreating(true)} />
  }
  const project = projects.data.find((item) => item.taskId === selected.taskId)!
  return (
    <VideoProjectWorkbench
      key={project.taskId}
      project={project}
      catalog={catalog.data}
      switcher={switcher}
      onNew={() => setCreating(true)}
      onChange={retain}
      onDeleted={removed}
      onOpenTask={onOpenTask}
    />
  )
}

function TaskSwitcher({ entries, value, onChange }: { entries: TaskEntry[]; value: string; onChange: (taskId: string) => void }) {
  const group = (video: boolean, label: string) => {
    const items = entries.filter((entry) => entry.video === video)
    return items.length > 0 && <optgroup label={label}>{items.map((entry) => <option key={entry.taskId} value={entry.taskId}>{entry.name}</option>)}</optgroup>
  }
  return <label><span>Task</span><select aria-label="Task" value={value} onChange={(event) => onChange(event.target.value)}>
    {group(true, 'Video footage')}
    {group(false, 'Recording footage')}
  </select></label>
}

/** The task workflow chooses the footage. A video comes first; recordings without a video use the recording form. */
function TaskCreator({ catalog, savedProjectCount, onVideoCreated, onRecordingCreated, onCancel }: { catalog: VideoCatalog; savedProjectCount: number; onVideoCreated: (project: VideoProject) => void; onRecordingCreated: (taskId: string) => void; onCancel?: () => void }) {
  const [workflow, setWorkflow] = useState<string[]>(() => defaultTaskWorkflow(['video_footage']))
  return <div className="task-create">
    <TaskWorkflow stage="create" value={workflow} onChange={setWorkflow} />
    {workflow.includes('video_footage')
      ? <VideoProjectCreator catalog={catalog} savedProjectCount={savedProjectCount} recordingFootage={workflow.includes('recording_footage')} onCreated={onVideoCreated} onCancel={onCancel} />
      : <RecordingTaskCreator onCreated={onRecordingCreated} onCancel={onCancel} />}
  </div>
}

function VideoProjectCreator({ catalog, savedProjectCount, recordingFootage, onCreated, onCancel }: { catalog: VideoCatalog; savedProjectCount: number; recordingFootage: boolean; onCreated: (project: VideoProject) => void; onCancel?: () => void }) {
  const [mode, setMode] = useState<'url' | 'upload'>('url')
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [pluginId, setPluginId] = useState('')
  const [options, setOptions] = useState<Record<string, unknown>>({})
  const compatible = catalog.sources.filter((source) => source.inputKinds.includes(mode))
  const selectedPlugin = compatible.find((source) => source.pluginId === pluginId)
  const mutation = useMutation({
    mutationFn: () => mode === 'upload'
      ? api.uploadVideo(name, 'webgame', file!, recordingFootage)
      : api.openVideoUrl({ name, engine: 'webgame', source_url: url, plugin_id: pluginId, options, ...(recordingFootage ? { recording_footage: true } : {}) }),
    onSuccess: onCreated,
  })
  const canSubmit = Boolean(name.trim() && (mode === 'upload' ? file : url.trim()))

  return (
    <div className="video-create-workspace">
      <div className="video-create-shell">
        <div className="video-create-story">
          <span className="eyebrow">Observed-play intake</span>
          <h1>Turn gameplay video into a playable game.</h1>
          <p>Choose the representative loop, generate reference frames, refine the gameplay brief, then start the Agent build.</p>
          <div className="video-create-signal"><MonitorPlay size={28} /><div><strong>{savedProjectCount} saved project{savedProjectCount === 1 ? '' : 's'}</strong><span>Source videos, reference frames, and builds</span></div></div>
        </div>
        <form className="video-source-form" onSubmit={(event) => { event.preventDefault(); if (canSubmit) mutation.mutate() }}>
          <div className="source-form-head"><div><FileVideo size={19} /><span><strong>Open source</strong><small>Video file, YouTube, Bilibili, or direct video URL</small></span></div>{onCancel && <button type="button" className="button ghost compact" onClick={onCancel}>Cancel</button>}</div>
          <div className="runtime-switch video-mode-switch">
            <button type="button" className={mode === 'url' ? 'selected' : ''} onClick={() => { setMode('url'); setPluginId(''); setOptions({}) }}>Video URL</button>
            <button type="button" className={mode === 'upload' ? 'selected' : ''} onClick={() => { setMode('upload'); setPluginId('upload_mp4'); setOptions({}) }}>Upload video</button>
          </div>
          <div className="source-form-body">
            <label className="wide"><span>Project name</span><input value={name} onChange={(event) => setName(event.target.value)} placeholder="Neon drift racer" autoFocus /></label>
            {mode === 'url' ? <label key="url-source" className="wide"><span>Video URL</span><input type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://youtube.com/watch?v=…" /></label> : <label key="upload-source" className="wide upload-drop"><span>Gameplay video</span><input aria-label="Gameplay video" type="file" accept="video/*,.mp4,.webm,.mkv,.mov,.m4v,.avi,.wmv,.flv,.mpg,.mpeg,.ts,.mts,.m2ts,.ogv,.3gp" onChange={(event) => setFile(event.target.files?.[0] ?? null)} /><strong>{file ? file.name : 'Choose a video recording'}</strong><small>{file ? `${(file.size / 1024 / 1024).toFixed(1)} MB selected` : 'Up to 512 MB · retained in this local workspace'}</small></label>}
            {mode === 'url' && <label className="wide"><span>Source provider</span><select value={pluginId} onChange={(event) => { setPluginId(event.target.value); setOptions({}) }}><option value="">Auto-detect</option>{compatible.map((source) => <option key={source.pluginId} value={source.pluginId}>{source.displayName}</option>)}</select></label>}
            {selectedPlugin?.options.map((option) => <PluginOptionField key={option.key} option={option} value={options[option.key] ?? option.default} onChange={(value) => setOptions((current) => ({ ...current, [option.key]: value }))} />)}
          </div>
          {mutation.error && <p className="inline-error">{mutation.error.message}</p>}
          <div className="source-form-actions"><span>{mutation.isPending ? 'Inspecting duration and source capability…' : 'Source metadata is validated before a project is created.'}</span><button className="button primary" disabled={!canSubmit || mutation.isPending}>{mutation.isPending ? <Activity className="spin" size={16} /> : <Plus size={16} />}{mutation.isPending ? 'Opening video' : 'Open video'}</button></div>
        </form>
      </div>
    </div>
  )
}

function PluginOptionField({ option, value, onChange }: { option: VideoCatalog['sources'][number]['options'][number]; value: unknown; onChange: (value: unknown) => void }) {
  if (option.widget === 'checkbox') return <label className="wide check-control"><input type="checkbox" checked={Boolean(value)} onChange={(event) => onChange(event.target.checked)} />{option.label}</label>
  if (option.widget === 'select') return <label className="wide"><span>{option.label}</span><select value={String(value ?? '')} onChange={(event) => onChange(event.target.value)}>{option.choices.map((choice) => <option key={String(choice)} value={String(choice)}>{String(choice)}</option>)}</select>{option.help && <small>{option.help}</small>}</label>
  return <label className="wide"><span>{option.label}</span><input type={option.widget === 'number' ? 'number' : 'text'} value={String(value ?? '')} min={option.minimum ?? undefined} max={option.maximum ?? undefined} step={option.step ?? undefined} onChange={(event) => onChange(option.widget === 'number' ? Number(event.target.value) : event.target.value)} />{option.help && <small>{option.help}</small>}</label>
}

function VideoProjectWorkbench({ project, catalog, switcher, onNew, onChange, onDeleted, onOpenTask }: { project: VideoProject; catalog: VideoCatalog; switcher: ReactNode; onNew: () => void; onChange: (project: VideoProject) => void; onDeleted: (taskId: string) => Promise<void>; onOpenTask: (taskId: string) => void }) {
  const queryClient = useQueryClient()
  const refreshBuild = useCallback(() => { queryClient.invalidateQueries({ queryKey: ['video-projects'] }) }, [queryClient])
  const [confirmDelete, setConfirmDelete] = useState(false)
  const deleteProject = useMutation({ mutationFn: () => api.deleteVideoProject(project.taskId), onSuccess: () => onDeleted(project.taskId) })
  const [start, setStart] = useState(project.clip?.startSeconds ?? 0)
  const [end, setEnd] = useState(project.clip?.endSeconds ?? Math.min(30, project.durationSeconds))
  const [fps, setFps] = useState(Number(project.referenceSettings.frame_interval_seconds ? 1 / Number(project.referenceSettings.frame_interval_seconds) : 2))
  const [resolution, setResolution] = useState(`${project.referenceSettings.frame_width ?? 640}x${project.referenceSettings.frame_height ?? 360}`)
  const [language, setLanguage] = useState(String(project.referenceSettings.gameplay_language ?? 'auto'))
  const [generateBrief, setGenerateBrief] = useState(project.referenceSettings.generate_gameplay_md !== false)
  const [processorId, setProcessorId] = useState(project.processorId || catalog.processors[0]?.pluginId || '')
  const [brief, setBrief] = useState(project.brief)
  const clipMutation = useMutation({ mutationFn: () => api.selectVideoClip(project.taskId, start, end), onSuccess: onChange })
  const prepareMutation = useMutation({ mutationFn: () => {
    const [width, height] = resolution.split('x').map(Number)
    return api.prepareVideoReference(project.taskId, processorId, { recommended_clip_seconds: 30, frame_interval_seconds: 1 / fps, frame_width: width, frame_height: height, sampling_strategy: 'uniform', generate_gameplay_md: generateBrief, gameplay_language: language })
  }, onSuccess: onChange })
  const briefMutation = useMutation({ mutationFn: () => api.saveVideoBrief(project.taskId, brief), onSuccess: onChange })
  const videoAgent = useQuery({
    queryKey: ['video-agent', project.taskId],
    queryFn: () => api.videoAgent(project.taskId),
    enabled: project.prepared,
    refetchInterval: (state) => ['queued', 'running'].includes(state.state.data?.status ?? '') ? 1000 : false,
  })
  const startVideoAgent = useMutation({
    mutationFn: (input?: { wiki?: WikiResearchConfig; features?: string[] }) => api.startVideoAgent(project.taskId, undefined, input?.wiki, input?.features),
    onSuccess: (next) => queryClient.setQueryData(['video-agent', project.taskId], next),
  })
  const cancelVideoAgent = useMutation({
    mutationFn: () => api.cancelVideoAgent(project.taskId),
    onSuccess: (next) => queryClient.setQueryData(['video-agent', project.taskId], next),
  })
  const activeMutation = clipMutation.isPending || prepareMutation.isPending
  const deletionBlocked = activeMutation || briefMutation.isPending || startVideoAgent.isPending || cancelVideoAgent.isPending || ['queued', 'running'].includes(videoAgent.data?.status ?? '') || ['queued', 'running'].includes(project.latestBuild?.status ?? '')
  const clipLength = Math.max(0, end - start)
  const estimatedFrames = Math.max(1, Math.min(1800, Math.floor(clipLength * fps)))

  useEffect(() => {
    setStart(project.clip?.startSeconds ?? 0)
    setEnd(project.clip?.endSeconds ?? Math.min(30, project.durationSeconds))
    setBrief(project.brief)
  }, [project.taskId, project.clip?.startSeconds, project.clip?.endSeconds, project.durationSeconds, project.brief])

  const stages = [
    { label: 'Source', done: true },
    { label: 'Clip', done: Boolean(project.clip) },
    { label: 'Reference', done: project.prepared },
    { label: 'Analyze', done: Boolean(videoAgent.data?.builderReady) },
    { label: 'Build', done: Boolean(project.latestBuild) },
  ]
  const nextStageIndex = stages.findIndex((stage) => !stage.done)
  return (
    <div className="video-studio">
      <header className="video-project-bar">
        {switcher}
        <div><span className={`status-pill ${videoAgent.data?.builderReady ? 'passed' : project.prepared ? 'ready' : 'ready'}`}>{videoAgent.data?.builderReady ? 'builder ready' : project.prepared ? 'analysis required' : project.clip ? 'clip ready' : 'source ready'}</span><button className="button secondary compact" onClick={onNew}><Plus size={15} /> New task</button><button className="button ghost compact delete-project-button" disabled={deletionBlocked} title={deletionBlocked ? 'Stop the active operation before deleting this project' : undefined} onClick={() => { deleteProject.reset(); setConfirmDelete(true) }}><Trash2 size={15} /> Delete project</button></div>
      </header>
      {confirmDelete && <DeleteProjectDialog name={project.name} pending={deleteProject.isPending} error={deleteProject.error} onCancel={() => { if (!deleteProject.isPending) setConfirmDelete(false) }} onDelete={() => deleteProject.mutate()} />}
      <div className="video-stage-track">{stages.map((stage, index) => <div key={stage.label} className={stage.done ? 'done' : index === nextStageIndex ? 'active' : ''}><i>{stage.done ? <Check size={13} /> : index + 1}</i><span><small>{stage.done ? 'Ready' : index === nextStageIndex ? 'Next' : 'Locked'}</small><strong>{stage.label}</strong></span></div>)}</div>
      <section className="video-studio-heading"><div><span className="eyebrow">{project.pluginId} · {project.engine}</span><h1>{project.name}</h1><p>{project.title} · {formatDuration(project.durationSeconds)}</p></div><button className="button ghost compact" onClick={() => onOpenTask(project.taskId)} disabled={!project.prepared}>Open benchmark task <ExternalLink size={15} /></button></section>
      <div className="video-evidence-grid">
        <section className="video-monitor-panel">
          <div className="panel-label"><MonitorPlay size={16} /><span><strong>Source monitor</strong><small>Choose a representative playable loop</small></span></div>
          <VideoPreview project={project} />
          <div className="clip-readout"><span>{formatDuration(start)}</span><i><b style={{ left: `${(start / project.durationSeconds) * 100}%`, width: `${(clipLength / project.durationSeconds) * 100}%` }} /></i><span>{formatDuration(end)}</span></div>
          <div className="clip-sliders">
            <label><span>In</span><input type="range" min={0} max={project.durationSeconds} step={0.1} value={start} disabled={project.buildsExist} onChange={(event) => setStart(Math.min(Number(event.target.value), end - .1))} /><input type="number" min={0} max={end} step={0.1} value={start} disabled={project.buildsExist} onChange={(event) => setStart(Number(event.target.value))} /></label>
            <label><span>Out</span><input type="range" min={0} max={project.durationSeconds} step={0.1} value={end} disabled={project.buildsExist} onChange={(event) => setEnd(Math.max(Number(event.target.value), start + .1))} /><input type="number" min={start} max={project.durationSeconds} step={0.1} value={end} disabled={project.buildsExist} onChange={(event) => setEnd(Number(event.target.value))} /></label>
          </div>
          <div className="clip-action"><span>{clipLength.toFixed(1)} seconds selected{clipLength > 60 ? ' · long clips create heavier Agent context' : ''}</span><button className="button primary compact" disabled={project.buildsExist || clipLength <= 0 || activeMutation} onClick={() => clipMutation.mutate()}>{clipMutation.isPending ? <Activity className="spin" size={15} /> : <Scissors size={15} />}{project.clip ? 'Update clip' : 'Use this clip'}</button></div>
          {clipMutation.error && <p className="inline-error">{clipMutation.error.message}</p>}
        </section>
        <section className="reference-config-panel">
          <div className="panel-label"><Activity size={16} /><span><strong>Reference inputs</strong><small>Timestamped visual guide for the Agent</small></span></div>
          {!project.clip ? <div className="config-gate"><Scissors size={24} /><strong>Select the loop first</strong><span>The reference controls unlock after a clip is materialized.</span></div> : <>
            <div className="reference-form">
              <label><span>Processor</span><select value={processorId} disabled={project.buildsExist} onChange={(event) => setProcessorId(event.target.value)}>{catalog.processors.map((processor) => <option key={processor.pluginId} value={processor.pluginId}>{processor.displayName}</option>)}</select></label>
              <label><span>Screenshots / second</span><input type="number" min={0.1} max={10} step={0.5} value={fps} disabled={project.buildsExist} onChange={(event) => setFps(Math.max(.1, Number(event.target.value)))} /></label>
              <label><span>Frame resolution</span><select value={resolution} disabled={project.buildsExist} onChange={(event) => setResolution(event.target.value)}><option value="640x360">640 × 360</option><option value="960x540">960 × 540</option><option value="1280x720">1280 × 720</option></select></label>
              <label><span>Brief language</span><select value={language} disabled={project.buildsExist} onChange={(event) => setLanguage(event.target.value)}><option value="auto">Auto</option><option value="chinese">Chinese</option><option value="english">English</option></select></label>
              <label className="check-control wide"><input type="checkbox" checked={generateBrief} disabled={project.buildsExist} onChange={(event) => setGenerateBrief(event.target.checked)} /> Generate an editable GAMEPLAY.md</label>
            </div>
            <div className="reference-estimate"><span><strong>{estimatedFrames}</strong> estimated frames</span><span>{resolution.replace('x', ' × ')}</span><span>uniform sampling</span></div>
            <div className="reference-prepare-action"><span>{project.buildsExist ? 'Settings are fixed because a Build Project exists.' : 'Preparing again safely replaces generated reference artifacts.'}</span><button className="button primary compact" disabled={project.buildsExist || prepareMutation.isPending} onClick={() => prepareMutation.mutate()}>{prepareMutation.isPending ? <Activity className="spin" size={15} /> : <PackageCheck size={15} />}{project.prepared ? 'Reprepare reference' : 'Prepare reference'}</button></div>
            {prepareMutation.error && <p className="inline-error">{prepareMutation.error.message}</p>}
          </>}
        </section>
      </div>
      {project.prepared && <section className="video-reference-review">
        <div className="reference-review-head"><div><PackageCheck size={18} /><span><strong>{project.frameCount} timestamped frames prepared</strong><small>{project.processorId} · representative frames shown below</small></span></div><span className="status-pill passed">validated inputs</span></div>
        <div className="frame-ribbon">{project.frames.map((frame) => <figure key={frame.name}><img src={frame.url} alt={`Reference ${frame.name}`} loading="lazy" /><figcaption>{frame.name}</figcaption></figure>)}</div>
        <div className="gameplay-brief-editor"><label><span>Gameplay description</span><textarea rows={9} value={brief} onChange={(event) => setBrief(event.target.value)} /><small>Describe visible mechanics and UI. Mark unseen controls as suggestions, not observed facts.</small></label><div><span>{briefMutation.isSuccess && brief === project.brief ? 'Saved to GAMEPLAY.md and public design.' : 'This brief travels with every Agent build.'}</span><button className="button secondary compact" disabled={briefMutation.isPending || brief === project.brief} onClick={() => briefMutation.mutate()}><Save size={15} /> Save description</button></div>{briefMutation.error && <p className="inline-error">{briefMutation.error.message}</p>}</div>
      </section>}
      {project.prepared && <VideoAgentAnalysis key={project.taskId} state={videoAgent.data} pending={videoAgent.isPending || startVideoAgent.isPending || cancelVideoAgent.isPending} error={videoAgent.error || startVideoAgent.error || cancelVideoAgent.error} onStart={(_configurationId, wiki, features) => startVideoAgent.mutate({ wiki, features })} onCancel={() => cancelVideoAgent.mutate()} onRetry={() => videoAgent.refetch()} />}
      {project.footage?.includes('recording_footage') && <section className="video-build-loop video-recording-footage">
        <div className="video-build-head"><div><Video size={18} /><span><strong>Recording footage</strong><small>GameGym sessions with input traces, entrances and evaluation cases for this task.</small></span></div></div>
        {project.prepared ? <div className="recording-task-workspace"><RecordingSections taskId={project.taskId} /></div>
          : <div className="config-gate"><PackageCheck size={24} /><strong>Prepare the reference first</strong><span>Recordings join the task once its reference inputs exist.</span></div>}
      </section>}
      {project.prepared && videoAgent.data?.builderReady && <section className="video-build-loop"><div className="video-build-head"><div><Bot size={18} /><span><strong>Build loop</strong><small>Run the analyzed video task through the existing isolated Agent harness.</small></span></div><button className="button ghost compact" onClick={() => onOpenTask(project.taskId)}>Open full workflow <ExternalLink size={14} /></button></div><AgentBuildAction key={project.taskId} taskId={project.taskId} blocked={false} footage={project.footage ?? ['video_footage']} onChange={refreshBuild} /></section>}
    </div>
  )
}

function DeleteProjectDialog({ name, pending, error, onCancel, onDelete }: { name: string; pending: boolean; error: Error | null; onCancel: () => void; onDelete: () => void }) {
  return <DeleteConfirmation title={`Delete “${name}”?`} description="This project will disappear from the workspace. Its source video, analysis and build history will be kept in the recovery folder." confirmLabel="Delete project" pending={pending} error={error} onCancel={onCancel} onConfirm={onDelete} />
}

function VideoAgentAnalysis({ state, pending, error, onStart, onCancel, onRetry }: { state?: VideoAgentState; pending: boolean; error: Error | null; onStart: (configurationId?: string, wiki?: WikiResearchConfig, features?: string[]) => void; onCancel: () => void; onRetry: () => void }) {
  const [wiki, setWiki] = useState(defaultWikiResearchConfig)
  const [features, setFeatures] = useState<string[]>([])
  const [documentName, setDocumentName] = useState('')
  useEffect(() => {
    if (!state?.documents.length) return
    if (!state.documents.some((item) => item.name === documentName)) setDocumentName(state.documents[0].name)
  }, [documentName, state?.documents])
  const selectedDocument = state?.documents.find((item) => item.name === documentName)
  const document = useQuery({
    queryKey: ['video-agent-document', selectedDocument?.url],
    queryFn: ({ signal }) => api.artifactText(selectedDocument!.url, signal),
    enabled: Boolean(selectedDocument),
    refetchInterval: state?.status === 'running' ? 3000 : false,
  })
  const running = state?.status === 'running' || state?.status === 'queued'
  const complete = Boolean(state?.builderReady)
  const terminal = state && !running && state.status !== 'not_started' && !complete
  return <section className={`video-agent-lab ${running ? 'live' : ''}`}>
    <div className="video-agent-head"><div className="agent-signal"><Bot size={20} /><i /></div><div><strong>{complete ? 'Video understanding complete' : state?.status === 'queued' ? 'Waiting for your agent' : running ? 'Your agent is analyzing' : terminal ? 'Video Agent stopped' : 'Analyze before building'}</strong><small>{state?.message || 'The Video Agent builds a durable gameplay specification from observed evidence.'}</small></div><span className={`status-pill ${complete ? 'passed' : running ? 'in_progress' : terminal ? 'failed' : 'ready'}`}>{complete ? 'Builder unlocked' : running ? 'Goal active' : terminal ? humanize(state?.status || 'stopped') : 'Required'}</span></div>
    {!state && pending ? <LoadingState compact /> : <>
      {state?.status === 'not_started' && <>
        <WikiResearchOptions value={wiki} onChange={setWiki} disabled={pending} />
        <WorkflowFeatures stage="video_agent" value={features} onChange={setFeatures} disabled={pending} />
        <div className="analysis-launch"><div><span className="analysis-mark"><Activity size={26} /></span><h3>Convert the clip into an implementation brief</h3><p>The Agent inspects overview frames, samples the recording when needed, and continuously revises mechanics, entities, world, presentation, evidence, and structured design documents until its own goal is complete.</p><ul><li>Victory and failure conditions are always handed to Builder</li><li>{wiki.enabled ? 'Video + Wiki sources' : 'Bound only to the selected gameplay clip'}</li><li>Done by the agent that opened this page</li><li>Builder stays locked until semantic completion</li></ul></div><button className="button primary" disabled={pending || Boolean(wikiResearchError(wiki))} onClick={() => onStart(undefined, wiki, features)}><Play size={16} />{pending ? 'Sending…' : 'Send the analysis to your agent'}</button></div>
      </>}
      {state && state.status !== 'not_started' && <>
        {state.wiki?.enabled && <WikiResearchSummary config={state.wiki} status={state.wikiStatus} />}
        <div className="analysis-status"><div><span><small>Model</small>{state.model}</span><span><small>Attempt</small>{state.attempt}</span><span><small>Goal</small>{state.goalStatus ? humanize(state.goalStatus) : running ? 'In progress' : 'Incomplete'}</span><span><small>Documents</small>{state.documents.length}</span><WorkflowFeatureSummary stage="video_agent" features={state.features ?? []} /></div>{running && <div className="analysis-progress"><i /></div>}</div>
        {state.contractAudit && <ContractAuditSummary audit={state.contractAudit} />}
        <VideoAgentLog events={state.events} terminal={state.terminal || ''} running={running} pending={pending} onRefresh={onRetry} />
        {state.events.length > 0 && <div className="analysis-events"><header><strong>Recent activity</strong><span>Persistent goal stream</span></header>{state.events.slice(-6).reverse().map((event, index) => <div key={`${String(event.type ?? 'event')}-${index}`}><span className="event-node" /><span><strong>{humanize(String(event.type ?? 'agent event'))}</strong><small>{String(event.message ?? event.status ?? event.goal_status ?? 'Evidence retained')}</small></span></div>)}</div>}
        {state.documents.length > 0 && <div className="analysis-documents"><aside>{state.documents.map((item) => <button key={item.name} className={documentName === item.name ? 'selected' : ''} onClick={() => setDocumentName(item.name)}><FileText size={15} /><span><strong>{item.name}</strong><small>{formatBytes(item.sizeBytes)}</small></span></button>)}</aside><div>{selectedDocument && <><header><strong>{selectedDocument.name}</strong><span>Builder handoff</span></header>{document.isPending ? <LoadingState compact /> : document.isError ? <ErrorState compact error={document.error} onRetry={() => document.refetch()} /> : <pre>{document.data?.slice(0, 200_000)}</pre>}</>}</div></div>}
        {state.errors.map((item) => <div className="inline-error" key={item}>{item}</div>)}
        <div className={`analysis-handoff ${complete ? 'ready' : ''}`}><div>{complete ? <ShieldCheck size={21} /> : <CircleAlert size={21} />}<span><strong>{complete ? 'Builder handoff is authoritative' : running ? 'Builder waits for goal completion' : 'Builder remains locked'}</strong><small>{complete ? 'Generated documents are bound into the task and copied directly into each Builder workspace.' : running ? 'Completion is decided by the persistent Video Agent goal, not by document count.' : 'Resume this persisted goal, or create a new project for a different source binding.'}</small></span></div>{running && <button className="button secondary compact" disabled={pending} onClick={onCancel}><Square size={14} />Cancel analysis</button>}{terminal && state.status !== 'blocked' && <button className="button primary compact" disabled={pending} onClick={() => onStart()}><RotateCcw size={14} />Resume analysis</button>}</div>
      </>}
    </>}
    {error && <div className="analysis-error"><span>{error.message}</span><button className="button secondary compact" onClick={onRetry}>Retry status</button></div>}
  </section>
}

function VideoPreview({ project }: { project: VideoProject }) {
  const youtube = youtubeEmbed(project.sourceUrl)
  if (youtube) return <div className="video-preview"><iframe src={youtube} title={`Gameplay source for ${project.name}`} allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowFullScreen /></div>
  if (project.previewUrl) return <div className="video-preview"><video src={project.previewUrl} controls preload="metadata" /></div>
  return <div className="video-preview unavailable"><MonitorPlay size={34} /><strong>Remote preview unavailable</strong><span>The clip can still be materialized from the registered source.</span></div>
}

function youtubeEmbed(value: string) {
  if (!value) return ''
  try {
    const url = new URL(value)
    const id = url.hostname.includes('youtu.be') ? url.pathname.slice(1) : url.searchParams.get('v')
    return id && /^[A-Za-z0-9_-]{6,20}$/.test(id) ? `https://www.youtube-nocookie.com/embed/${id}` : ''
  } catch { return '' }
}

function formatDuration(seconds: number) {
  const total = Math.max(0, Math.round(seconds))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

