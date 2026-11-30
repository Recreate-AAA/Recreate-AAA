import { useId, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { MapPin, Plus } from 'lucide-react'
import { api } from '../api'
import type { TaskSummary } from '../types'
import { CheckpointEditor } from '../components/CheckpointEditor'
import { DevelopmentInputEditor } from '../components/DevelopmentInputEditor'
import { RecordingLibrary } from '../components/RecordingLibrary'
import { TaskPackage } from '../components/TaskPackage'
import { Tabs } from '../components/Tabs'

type Section = 'overview' | 'recordings' | 'inputs' | 'entrances' | 'files'

/** Package areas that have a dedicated editor; anything else opens in All files. */
const AREA_SECTIONS: Record<string, Section> = {
  'development/drafts/default/files': 'inputs',
  recordings: 'recordings',
  'checkpoints.json': 'entrances',
}

/** Turn recorded footage and input traces into a AAA-quality game that is playable on the web, starting from an empty Web project. */
export function RecordingTaskCreator({ onCreated, onCancel }: { onCreated: (taskId: string) => void; onCancel?: () => void }) {
  const client = useQueryClient()
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [instruction, setInstruction] = useState('')
  const create = useMutation({ mutationFn: () => api.createRecordingTask({ task_id: id, name, instruction }),
    onSuccess: async task => { await client.invalidateQueries({ queryKey: ['bootstrap'] }); onCreated(task.taskId) } })
  return <div className="recording-task-workspace"><section className="evaluator-console"><div className="evaluator-head"><div><strong>Create a task from recordings</strong></div>{onCancel && <button className="button ghost compact" onClick={onCancel}>Cancel</button>}</div>
    <div className="structured-form">
      <p>Turn recorded footage and input traces into a AAA-quality game that is playable on the web. Builds start from an empty Web project with no supplied game assets.</p>
      <div className="form-grid two">
        <label><span>Task ID</span><input value={id} onChange={event => setId(event.target.value)} placeholder="my-game" /></label>
        <label><span>Task name</span><input value={name} onChange={event => setName(event.target.value)} /></label>
      </div>
      <label><span>Initial instructions</span><textarea rows={5} value={instruction} onChange={event => setInstruction(event.target.value)} /></label>
      <p>Target: Web. Edit instructions and select development videos after creation.</p>
      <button className="button primary" disabled={!id.trim() || !name.trim() || create.isPending} onClick={() => create.mutate()}>Create task</button>
      {create.error && <p className="inline-error">{create.error.message}</p>}
    </div>
  </section></div>
}

export function RecordingTask({ task, onBuild, switcher, onNew }: { task: TaskSummary; onBuild: (taskId: string) => void; switcher: ReactNode; onNew: () => void }) {
  return <div className="video-studio">
    <header className="video-project-bar">{switcher}<div><button className="button secondary compact" onClick={onNew}><Plus size={15} /> New task</button></div></header>
    <div className="recording-task-workspace">
      <div className="case-toolbar"><h1>{task.name}</h1><button className="button primary" onClick={() => onBuild(task.taskId)}>Open in Build</button></div>
      <RecordingSections taskId={task.taskId} />
    </div>
  </div>
}

/** The recording footage of a task: its library, development inputs, entrances, evaluation cases and files. */
export function RecordingSections({ taskId }: { taskId: string }) {
  const client = useQueryClient()
  const panelId = useId()
  const [section, setSection] = useState<Section>('overview')
  const [visited, setVisited] = useState<Set<Section>>(() => new Set(['overview']))
  const [fileFocus, setFileFocus] = useState<string>()
  const library = useQuery({ queryKey: ['recording-library', taskId], queryFn: () => api.recordingLibrary(taskId) })
  const entrances = useQuery({ queryKey: ['checkpoints', taskId], queryFn: () => api.checkpoints(taskId) })
  const open = (next: Section) => { setSection(next); setVisited(previous => previous.has(next) ? previous : new Set([...previous, next])) }
  const label = (text: string, count?: number) => <>{text}{count !== undefined && <span className="tab-count">{count}</span>}</>
  const recordings = library.data?.recordings ?? []
  const panels: Array<{ id: Section; title: string; content: ReactNode; count?: number }> = [
    { id: 'overview', title: 'Overview', content: <TaskPackage taskId={taskId} browser={false} onArea={(area, file) => {
      const target = AREA_SECTIONS[area]
      if (target) open(target)
      else { setFileFocus(file); open('files') }
    }} /> },
    { id: 'recordings', title: 'Recordings', count: library.data?.recordings.length, content: <RecordingLibrary taskId={taskId} /> },
    { id: 'inputs', title: 'Agent inputs', content: <DevelopmentInputEditor taskId={taskId} defaults showCheckpoints={false} filesInitiallyOpen /> },
    { id: 'entrances', title: 'Entrances', count: entrances.data?.checkpoints.length, content: <section className="evaluator-console">
      <div className="evaluator-head"><div><MapPin size={18} /><span><strong>Startup entrances</strong><small>Initial playable states, and the entrance each recording starts from.</small></span></div></div>
      <div className="structured-form"><CheckpointEditor taskId={taskId} recordings={recordings} collapsible={false} /></div>
    </section> },
    { id: 'files', title: 'All files', content: <TaskPackage taskId={taskId} cards={false} focus={fileFocus} /> },
  ]
  return <>
    <Tabs label="Task sections" className="editor-tabs task-subnav" panelId={panelId} value={section} onChange={open}
      items={panels.map(panel => ({ id: panel.id, label: panel.title, content: label(panel.title, panel.count) }))} />
    <div id={panelId} role="tabpanel" aria-label={panels.find(panel => panel.id === section)?.title} className="task-section">
      {panels.filter(panel => visited.has(panel.id)).map(panel => <div key={panel.id} hidden={panel.id !== section}>{panel.content}</div>)}
    </div>
  </>
}
