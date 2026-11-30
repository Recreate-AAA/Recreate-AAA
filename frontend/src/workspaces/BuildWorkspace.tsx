import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import AgentBuildAction from '../components/AgentBuildAction'
import type { TaskSummary } from '../types'

export type BuildSelection = { taskId: string; draftId?: string; runId?: string }

export default function BuildWorkspace({ tasks, selection, onSelect }: {
  tasks: TaskSummary[]
  selection: BuildSelection
  onSelect: (selection: BuildSelection) => void
}) {
  const queryClient = useQueryClient()
  const drafts = useQuery({ queryKey: ['development-drafts', selection.taskId], queryFn: () => api.developmentDrafts(selection.taskId), enabled: Boolean(selection.taskId) })
  const task = tasks.find(item => item.taskId === selection.taskId)
  const footage = task?.footage?.length ? task.footage : undefined
  return <section className="experiment-development">
    <h1>Build</h1>
    <p>Choose a task, prepare its development inputs, and start an agent build. Play and evaluate the results in Built games.</p>
    <label><span>New development experiment</span>
      <select value={selection.taskId} onChange={event => onSelect({ taskId: event.target.value })}>
        <option value="">Choose a task…</option>
        {tasks.map(task => <option key={task.taskId} value={task.taskId}>{task.name}</option>)}
      </select>
    </label>
    {!tasks.length && <p>Create a task in Repo to Game or Video to Game to get started.</p>}
    {!!drafts.data?.length && <label><span>Saved build task</span>
      <select value={selection.draftId ?? ''} onChange={event => onSelect({ taskId: selection.taskId, draftId: event.target.value || undefined })}>
        <option value="">New or remembered draft</option>
        {drafts.data.map(draft => <option key={draft.draftId} value={draft.draftId}>{draft.name}</option>)}
      </select>
    </label>}
    {drafts.error && <p role="alert">{drafts.error.message}</p>}
    {selection.taskId && <AgentBuildAction
      key={`${selection.taskId}:${selection.draftId ?? selection.runId ?? 'new'}`}
      taskId={selection.taskId} initialDevelopmentDraft={selection.draftId}
      initialRunId={selection.runId} useDevelopmentInputs footage={footage} blocked={false}
      onChange={() => { void queryClient.invalidateQueries({ queryKey: ['runs'] }) }}
    />}
  </section>
}
