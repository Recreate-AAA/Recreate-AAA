import { useEffect, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import type { Checkpoints } from '../types'

export function CheckpointEditor({ taskId, recordings, collapsible = true }: {
  taskId: string; recordings: Array<{ sessionId: string; label: string }>; collapsible?: boolean
}) {
  const client = useQueryClient()
  const key = ['checkpoints', taskId]
  const query = useQuery({ queryKey: key, queryFn: () => api.checkpoints(taskId) })
  const [value, setValue] = useState<Checkpoints>({ checkpoints: [], recordings: {} })
  useEffect(() => { if (query.data) setValue(query.data) }, [query.data])
  const save = useMutation({ mutationFn: () => api.saveCheckpoints(taskId, value), onSuccess: data => client.setQueryData(key, data) })
  const updateEntry = (index: number, change: Partial<Checkpoints['checkpoints'][number]>) => {
    const oldId = value.checkpoints[index].id
    const recordings = change.id === undefined ? value.recordings : Object.fromEntries(
      Object.entries(value.recordings).map(([sid, id]) => [sid, id === oldId ? change.id! : id]),
    )
    setValue({ checkpoints: value.checkpoints.map((entry, i) => i === index ? { ...entry, ...change } : entry), recordings })
  }
  const removeEntry = (index: number) => setValue({
    checkpoints: value.checkpoints.filter((_, i) => i !== index),
    recordings: Object.fromEntries(Object.entries(value.recordings).filter(([, id]) => id !== value.checkpoints[index].id)),
  })
  const associate = (session: string, checkpoint: string) => {
    const recordings = { ...value.recordings }
    if (checkpoint) recordings[session] = checkpoint
    else delete recordings[session]
    setValue({ ...value, recordings })
  }
  const dirty = JSON.stringify(value) !== JSON.stringify(query.data)
  const body: ReactNode = <>
    <p className="case-help">Describe each playable entrance and associate recordings with it. Web games start with ?checkpoint=ID; Godot games supply entrance scenes. No readiness signal is required. Save before starting a new experiment or evaluation.</p>
    {query.isPending ? <p>Loading checkpoints…</p> : <>
      {value.checkpoints.map((entry, index) => <CheckpointEntry key={index} entry={entry}
        onChange={change => updateEntry(index, change)} onRemove={() => removeEntry(index)}
        usedBy={Object.values(value.recordings).filter(id => id === entry.id).length} />)}
      <button className="button secondary" onClick={() => setValue({ ...value, checkpoints: [...value.checkpoints, { id: '', description: '' }] })}>Add checkpoint</button>
      {recordings.length > 0 && <details className="input-group checkpoint-assignments">
        <summary>Starting checkpoint for each recording<span>{recordings.filter(item => value.recordings[item.sessionId]).length} of {recordings.length} assigned; the rest use normal startup</span></summary>
        <fieldset className="checkpoint-associations"><legend className="sr-only">Starting checkpoint for each recording</legend>
          {recordings.map(recording => <label key={recording.sessionId}><span>Starting checkpoint · {recording.label}</span><select value={value.recordings[recording.sessionId] ?? ''} onChange={e => associate(recording.sessionId, e.target.value)}>
            <option value="">Normal startup</option>{value.checkpoints.filter(e => e.id).map(entry => <option key={entry.id} value={entry.id}>{entry.id}</option>)}
          </select></label>)}
        </fieldset>
      </details>}
      <div className="checkpoint-save"><span className="case-help">{dirty ? 'Unsaved changes' : 'Checkpoints saved'}</span>
        <button className="button primary" disabled={save.isPending || !!query.error || !dirty} onClick={() => save.mutate()}>Save checkpoints</button></div>
    </>}
    {(query.error || save.error) && <p className="inline-error">{(query.error || save.error)?.message}</p>}
  </>
  return collapsible
    ? <details className="checkpoint-editor"><summary>Startup checkpoints</summary>{body}</details>
    : <div className="checkpoint-editor expanded">{body}</div>
}

/** One entrance as a folded row; a new entrance without an ID starts open for editing. */
function CheckpointEntry({ entry, onChange, onRemove, usedBy }: {
  entry: Checkpoints['checkpoints'][number]; onChange: (change: Partial<Checkpoints['checkpoints'][number]>) => void
  onRemove: () => void; usedBy: number
}) {
  const [open, setOpen] = useState(!entry.id)
  return <details className="checkpoint-entry" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <code>{entry.id || 'New checkpoint'}</code>
      <span className="checkpoint-summary">{entry.description || 'No initial state described yet.'}</span>
      <span className="package-note">{usedBy} recording{usedBy === 1 ? '' : 's'}</span>
    </summary>
    <div className="structured-form">
      <label><span>Checkpoint ID</span><input value={entry.id} onChange={e => onChange({ id: e.target.value })} /></label>
      <label><span>Initial playable state</span><textarea rows={4} value={entry.description} onChange={e => onChange({ description: e.target.value })} /></label>
      <button className="button secondary" onClick={onRemove}>Remove checkpoint</button>
    </div>
  </details>
}
