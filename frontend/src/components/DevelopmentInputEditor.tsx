import { CheckpointEditor } from './CheckpointEditor'
import { MarkdownView, PackageBrowser } from './PackageBrowser'
import { useEffect, useId, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FileVideo, Play, RotateCcw, Save, Trash2 } from 'lucide-react'
import { api } from '../api'
import type { DevelopmentInputs } from '../types'

const INSTRUCTION = 'instruction.md'

/** Browser storage for one remembered draft: its id, and the instruction edits not saved yet. */
function rememberedDraft(storageKey: string | undefined) {
  const read = (name: string) => { try { return storageKey ? window.localStorage.getItem(name) : null } catch { return null } }
  const write = (name: string, value: string | null) => {
    if (!storageKey) return
    try { if (value === null) window.localStorage.removeItem(name); else window.localStorage.setItem(name, value) } catch { /* Storage is a convenience; the saved draft stays on the server. */ }
  }
  return {
    id: () => read(storageKey ?? ''),
    remember: (id: string) => write(storageKey ?? '', id),
    unsaved: (id: string) => read(`${storageKey}.unsaved.${id}`),
    keepUnsaved: (id: string, text: string | null) => write(`${storageKey}.unsaved.${id}`, text),
  }
}

export function DevelopmentInputEditor({ taskId, draftId, defaults = false, onState, showCheckpoints = defaults, filesInitiallyOpen = false, rememberAs }: {
  taskId: string; draftId?: string; defaults?: boolean; onState?: (draft: string, dirty: boolean, data: DevelopmentInputs) => void
  showCheckpoints?: boolean; filesInitiallyOpen?: boolean
  /** Browser storage key: reopen the last draft shown here (instead of a new copy of the defaults) and keep unsaved instruction edits. */
  rememberAs?: string
}) {
  const instance = useId()
  const client = useQueryClient()
  const storage = rememberedDraft(defaults ? undefined : rememberAs)
  const key = ['development-inputs', taskId, defaults ? 'default' : draftId ?? instance]
  const query = useQuery({ queryKey: key, queryFn: async () => {
    const stored = defaults || draftId ? null : storage.id()
    const data = defaults || draftId ? await api.developmentInputs(taskId, defaults ? 'default' : draftId)
      // A remembered draft that no longer exists falls back to a new copy of the task defaults.
      : (stored ? await api.developmentInputs(taskId, stored).catch(() => null) : null) ?? await api.newDevelopmentDraft(taskId)
    if (!Array.isArray(data.files) || !Array.isArray(data.recordings)) throw new Error('Development inputs are unavailable')
    storage.remember(data.draftId)
    return data
  }, retry: false })
  const [instruction, setInstruction] = useState('')
  const [editing, setEditing] = useState(false)
  const [mode, setMode] = useState<'video' | 'session'>('video')
  const [selected, setSelected] = useState<string[]>([])
  const [path, setPath] = useState('documentation/notes.md')
  const [text, setText] = useState('')
  const [textDirty, setTextDirty] = useState(false)
  const [count, setCount] = useState(12)
  const [error, setError] = useState('')
  const [filesOpen, setFilesOpen] = useState(filesInitiallyOpen)
  const [fileEditorOpen, setFileEditorOpen] = useState(false)
  const [selectedFile, setSelectedFile] = useState<string>()
  const [loadedDraft, setLoadedDraft] = useState<string>()
  const [preview, setPreview] = useState<string>()
  useEffect(() => {
    if (query.data) { setInstruction(storage.unsaved(query.data.draftId) ?? query.data.instruction); setSelected(query.data.recordingIds); setMode(query.data.recordingMode ?? 'video'); setLoadedDraft(query.data.draftId) }
  }, [query.data])
  // Unsaved instruction edits survive a reload of the page; saving (or undoing them) clears the copy.
  // Only once the textarea shows this draft, so a stale instruction is never kept for another one.
  useEffect(() => { if (query.data && loadedDraft === query.data.draftId) storage.keepUnsaved(query.data.draftId, instruction !== query.data.instruction ? instruction : null) }, [instruction, query.data, loadedDraft])
  const dirty = !!query.data && (mode !== (query.data.recordingMode ?? 'video') || instruction !== query.data.instruction || JSON.stringify(selected) !== JSON.stringify(query.data.recordingIds))
  const change = useMutation({ mutationFn: (operation: () => Promise<DevelopmentInputs>) => operation(), onSuccess: data => { client.setQueryData(key, data); storage.remember(data.draftId); setError(''); void client.invalidateQueries({ queryKey: ['task-package', taskId] }) } })
  useEffect(() => { if (query.data) onState?.(query.data.draftId, dirty || textDirty || change.isPending, query.data) }, [query.data, dirty, textDirty, change.isPending, onState])
  // The instruction is edited above, so the file browser lists only the other files.
  const otherFiles = useMemo(() => (query.data?.files ?? []).filter(file => file.path !== INSTRUCTION), [query.data?.files])
  const known = useMemo(() => new Map((query.data?.files ?? []).map(file => [file.path, file])), [query.data?.files])
  const fileUrl = (name: string) => `/api/tasks/${encodeURIComponent(taskId)}/development-inputs/${encodeURIComponent(query.data!.draftId)}/file?path=${encodeURIComponent(name)}`
  if (query.isPending) return <p>Loading development inputs…</p>
  if (query.error) return <p className="inline-error">{query.error.message}</p>
  const data = query.data!
  const busy = change.isPending
  const showEditor = editing || !instruction.trim()
  const previewed = data.recordings.find(item => item.sessionId === preview)
  const openFile = (target: string) => { setSelectedFile(target); setFilesOpen(true) }
  return <section className="evaluator-console development-editor">
    <div className="evaluator-head"><div><FileVideo size={18}/><span><strong>{defaults ? 'Default development inputs' : 'Development inputs for this experiment'}</strong><small>{defaults ? 'Starting material for future experiments.' : 'Instructions and recording selection are independent. Shared files follow their source until build start; edits here are saved only in this draft. Build start freezes the saved inputs.'}{rememberAs && !defaults && ' This draft and unsaved instruction edits survive a reload.'}</small></span></div>
      {rememberAs && !defaults && <button type="button" className="button secondary compact" disabled={busy} onClick={() => { storage.keepUnsaved(data.draftId, null); change.mutate(() => api.newDevelopmentDraft(taskId)) }}><RotateCcw size={14}/>Start from task defaults</button>}</div>
    <div className="structured-form">
      {data.name && <h2>{data.name}</h2>}
      <div className="instruction-panel">
        <div className="instruction-head">
          <strong>Development instruction</strong>
          {instruction.trim() && <div className="segmented" role="group" aria-label="Instruction view">
            <button type="button" aria-pressed={!showEditor} onClick={() => setEditing(false)}>Preview</button>
            <button type="button" aria-pressed={showEditor} onClick={() => setEditing(true)}>Edit</button>
          </div>}
        </div>
        {showEditor
          ? <label><span className="sr-only">Development instruction</span><textarea rows={16} value={instruction} onChange={e => setInstruction(e.target.value)} /></label>
          : <div className="instruction-preview"><MarkdownView text={instruction} path={INSTRUCTION} known={known} fileUrl={fileUrl} onOpen={openFile} /></div>}
      </div>

      <details className="input-group">
        <summary>Recordings given to the agent<span>{selected.length} of {data.recordings.length} selected · {mode === 'session' ? 'complete sessions' : 'video only'}</span></summary>
        <div className="input-group-body">
          <p className="case-help">Select any number, including none. Complete sessions include videos, input traces and metadata. Unselected recordings and evaluation rubrics are never added.</p>
          <label><span>Recording inputs</span><select value={mode} onChange={e => setMode(e.target.value as 'video' | 'session')}><option value="video">Video only</option><option value="session">Complete recording session</option></select></label>
          <div className="recording-choices">
            {data.recordings.map(item => <div className="recording-choice" key={item.sessionId}>
              <label className="check-control"><input type="checkbox" checked={selected.includes(item.sessionId)} onChange={e => setSelected(e.target.checked ? [...selected, item.sessionId] : selected.filter(id => id !== item.sessionId))}/>{item.label}</label>
              <button type="button" className="icon-button" aria-label={`Preview ${item.label}`} aria-pressed={preview === item.sessionId} title="Preview video" onClick={() => setPreview(preview === item.sessionId ? undefined : item.sessionId)}><Play size={14}/></button>
            </div>)}
          </div>
          {previewed && <figure className="recording-preview" key={previewed.sessionId} ref={el => el?.scrollIntoView?.({block: 'nearest', behavior: 'smooth'})}>
            <video controls autoPlay preload="metadata" src={previewed.videoUrl}/><figcaption>{previewed.label}</figcaption>
          </figure>}
          {!data.recordings.length && <p className="case-help">No recordings yet. Files and instructions can be used on their own.</p>}
        </div>
      </details>

      <div className="input-save"><span className="case-help">{dirty ? 'Unsaved changes to the instruction or recordings' : 'Instruction and recordings saved'}</span><button className="button primary" disabled={busy || !dirty} onClick={() => change.mutate(() => api.saveDevelopmentInputs(taskId, data.draftId, instruction, selected, mode))}><Save size={15}/>Save selection</button></div>

      {showCheckpoints && <CheckpointEditor taskId={taskId} recordings={data.recordings} />}

      <details className="input-group" open={filesOpen} onToggle={e => setFilesOpen(e.currentTarget.open)}>
        <summary>Files given to the agent<span>{otherFiles.length} file{otherFiles.length === 1 ? '' : 's'} besides the instruction</span></summary>
        <div className="input-group-body">
          <p className="case-help">Every listed file is included. Assets under assets/ are copied into the candidate project. Add or remove files to change the information available to the agent.</p>
          <PackageBrowser files={otherFiles} fileUrl={fileUrl} selected={selectedFile} onSelect={setSelectedFile}
            emptyText="No files besides the instruction. Add one below."
            actions={file => <>
              <button className="button secondary compact" disabled={busy || dirty || file.bytes > 2_000_000 || !/\.(md|txt|json|csv|yaml|yml)$/i.test(file.path)} onClick={async () => { try { const response = await fetch(fileUrl(file.path)); if (!response.ok) throw new Error('Could not read file'); setPath(file.path); setText(await response.text()); setTextDirty(false); setFileEditorOpen(true) } catch (e) { setError(String(e)) } }}>Edit text</button>
              <button aria-label={`Remove ${file.path}`} className="button secondary compact" disabled={busy || dirty} onClick={() => change.mutate(() => api.writeDevelopmentFile(taskId, data.draftId, file.path, null))}><Trash2 size={14}/></button>
            </>} />
          <details className="input-subgroup" open={fileEditorOpen} onToggle={e => setFileEditorOpen(e.currentTarget.open)}>
            <summary>Add or replace a file</summary>
            <label><span>Destination path</span><input value={path} onChange={e => setPath(e.target.value)}/></label>
            <label><span>Upload or replace file at this path</span><input type="file" disabled={busy || dirty} onChange={e => { const file = e.target.files?.[0]; if (file) change.mutate(() => api.writeDevelopmentFile(taskId, data.draftId, path, file)); e.target.value = '' }}/></label>
            <label><span>Contents of the text file</span><textarea rows={8} value={text} onChange={e => { setText(e.target.value); setTextDirty(true) }}/></label>
            <button className="button secondary" disabled={busy || dirty || !path} onClick={() => change.mutate(() => api.writeDevelopmentFile(taskId, data.draftId, path, new Blob([text], {type:'text/plain'})), { onSuccess: () => setTextDirty(false) })}>Save text file</button>
          </details>
          {textDirty && <p className="case-help">Save the text file before starting the build.</p>}
        </div>
      </details>

      <details className="input-group">
        <summary>More input tools<span>Screenshots and task assets</span></summary>
        <div className="input-group-body">
          <p className="case-help">Extract screenshots to replace a selected video with ordinary image files; that video is removed from the selection. Save your selection first.</p>
          <label><span>Screenshot count</span><input type="number" min={1} max={120} value={count} onChange={e => setCount(Number(e.target.value))}/></label>
          {selected.map(id => <button key={id} className="button secondary" disabled={busy || dirty || !Number.isInteger(count) || count < 1 || count > 120} onClick={() => change.mutate(() => api.extractDevelopmentScreenshots(taskId, data.draftId, id, count))}>Extract screenshots · {id}</button>)}
          <button className="button secondary" disabled={busy || dirty} onClick={() => change.mutate(() => api.importDevelopmentAssets(taskId, data.draftId))}>Import assets from the saved selection for this task</button>
        </div>
      </details>
      {(change.error || error) && <p className="inline-error">{change.error?.message || error}</p>}
    </div>
  </section>
}
