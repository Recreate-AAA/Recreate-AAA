import { ChevronRight, FolderOpen, RefreshCw, Video } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'

/** Each recording shows its entrance, whether builds receive it, and the evaluation cases using it. */
export function RecordingLibrary({ taskId }: { taskId: string }) {
  const client = useQueryClient()
  const state = useQuery({ queryKey: ['recording-library', taskId], queryFn: () => api.recordingLibrary(taskId) })
  const inputs = useQuery({ queryKey: ['development-inputs', taskId, 'default'], queryFn: () => api.developmentInputs(taskId, 'default') })
  const entrances = useQuery({ queryKey: ['checkpoints', taskId], queryFn: () => api.checkpoints(taskId) })
  const evaluator = useQuery({ queryKey: ['evaluator', taskId], queryFn: () => api.evaluator(taskId) })
  const open = useMutation({ mutationFn: () => api.openRecordingFolder(taskId) })
  const refresh = () => {
    void state.refetch()
    void client.invalidateQueries({ queryKey: ['development-inputs', taskId] })
    void client.invalidateQueries({ queryKey: ['evaluator', taskId] })
    void client.invalidateQueries({ queryKey: ['task-package', taskId] })
  }
  const recordings = state.data?.recordings ?? []
  const given = new Set(inputs.data?.recordingIds ?? [])
  const cases = (sessionId: string) => (evaluator.data?.cases ?? []).filter(item => item.recording_id === sessionId).length
  return <section className="evaluator-console">
    <div className="evaluator-head"><div><Video size={18} /><span><strong>Recording library</strong><small>Import complete GameGym session folders.</small></span></div></div>
    <div className="structured-form">
      <div className="case-toolbar">
        <button className="button secondary" disabled={open.isPending} onClick={() => open.mutate()}><FolderOpen size={16} />Open recordings folder</button>
        <button className="button secondary" disabled={state.isFetching} onClick={refresh}><RefreshCw size={16} />Refresh recordings</button>
      </div>
      <details className="input-subgroup"><summary>How to add recordings</summary>
        <p>Copy each session into its own folder below, then refresh. Keep its video (WebM, MP4, MKV or MOV), input.jsonl and session_metadata.json together. Frame timestamps are optional. MKV and MOV playback uses a cached MP4 copy; originals are retained.</p>
        {state.data && <code className="recording-folder-path">{state.data.folder}</code>}
      </details>
      {state.isPending && <p>Loading recordings…</p>}
      {(state.error || open.error) && <p className="inline-error">{(state.error || open.error)?.message}</p>}
      {state.data?.warnings.map(warning => <p className="inline-error" key={warning}>{warning}</p>)}
      {recordings.length > 0 && <p className="case-help">
        {recordings.length} recording{recordings.length === 1 ? '' : 's'} · {recordings.filter(item => given.has(item.sessionId)).length} given to the agent · {recordings.filter(item => cases(item.sessionId)).length} used by evaluation cases. Change the agent selection under Agent inputs and entrances under Entrances.
      </p>}
      <div className="recording-list">
        {recordings.map(recording => {
          const entrance = entrances.data?.recordings[recording.sessionId]
          const count = cases(recording.sessionId)
          return <details className="case-recording" key={recording.sessionId}>
            <summary><ChevronRight size={14} className="recording-chevron" aria-hidden="true" />
              <span className="recording-name">{recording.label}</span>
              <span className="recording-tags">
                {entrance && <span className="package-note" title="Starting checkpoint">{entrance}</span>}
                {given.has(recording.sessionId) && <span className="package-note agent">Agent input</span>}
                {count > 0 && <span className="package-note hidden">{count} evaluation case{count === 1 ? '' : 's'}</span>}
              </span>
            </summary>
            <video controls preload="none" src={recording.videoUrl} />
          </details>
        })}
      </div>
      {state.data && !recordings.length && <p>No complete recordings yet. You can still prepare instructions and start a build.</p>}
    </div>
  </section>
}
