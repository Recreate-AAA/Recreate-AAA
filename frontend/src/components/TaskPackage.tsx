import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Package, RefreshCw } from 'lucide-react'
import { api } from '../api'
import type { PackageFile } from '../types'
import { PackageBrowser, representativeFile, type FolderNote } from './PackageBrowser'

type Area = { title: string; path: string; note: string; audience?: FolderNote['audience']; unit?: (files: PackageFile[]) => string }

const distinct = (files: PackageFile[], depth: number) => new Set(files.map(file => file.path.split('/').slice(0, depth).join('/'))).size
const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`

const AREAS: Area[] = [
  { title: 'Agent inputs', path: 'development/drafts/default/files', audience: 'agent',
    note: 'Instruction, documents and assets that new builds receive, together with the selected recordings.' },
  { title: 'Recording library', path: 'recordings',
    note: 'Reference sessions: video, input trace and metadata. Builds receive only the selected recordings.',
    unit: files => plural(distinct(files.filter(file => file.path.split('/').length > 2), 2), 'session') },
  { title: 'Evaluation cases', path: 'evaluator', audience: 'hidden',
    note: 'Judge cases and rubrics used to score builds. Never given to the agent.',
    unit: files => plural(distinct(files.filter(file => file.path.startsWith('evaluator/judge_cases/')), 3), 'case') },
  { title: 'Startup entrances', path: 'checkpoints.json', note: 'Checkpoint IDs, their initial states and recording associations.' },
  { title: 'Task manifest', path: 'benchmark.json', note: 'Task settings, engine and fallback instruction.' },
  { title: 'Frozen build inputs', path: 'development/revisions',
    note: 'Exact copies of the inputs captured when each build started.',
    unit: files => plural(distinct(files, 3), 'snapshot') },
  { title: 'Starter project', path: 'task', note: 'Scaffold copied into each new build.' },
]

function describe(folder: string): FolderNote | undefined {
  if (folder === 'development/drafts/default/files') return { label: 'Given to the agent', audience: 'agent', detail: AREAS[0].note }
  if (folder === 'development/drafts/default') return { label: 'Task defaults', detail: 'The default draft: its recording selection and the files given to the agent.' }
  if (/^development\/drafts\/[^/]+(\/files)?$/.test(folder)) return { label: 'Experiment draft', detail: 'An experiment-specific copy of the agent inputs.' }
  if (folder === 'development/revisions') return { label: 'Frozen inputs', detail: AREAS[5].note }
  if (folder === 'recordings') return { label: 'Recording library', detail: AREAS[1].note }
  if (folder === 'evaluator') return { label: 'Hidden from agent', audience: 'hidden', detail: AREAS[2].note }
  if (folder === 'task') return { label: 'Starter project', detail: AREAS[6].note }
  return undefined
}

/**
 * Area cards summarize the package; the browser lists every stored file. `onArea` lets a host
 * page route a card to its own editor instead of selecting the file in the browser.
 */
export function TaskPackage({ taskId, cards = true, browser = true, focus, onArea }: {
  taskId: string; cards?: boolean; browser?: boolean; focus?: string
  onArea?: (area: string, file: string | undefined) => void
}) {
  const state = useQuery({ queryKey: ['task-package', taskId], queryFn: () => api.taskPackage(taskId) })
  const inputs = useQuery({ queryKey: ['development-inputs', taskId, 'default'], queryFn: () => api.developmentInputs(taskId, 'default'), enabled: cards })
  const [selected, setSelected] = useState<string>()
  useEffect(() => { if (focus) setSelected(focus) }, [focus])
  const files = state.data?.files ?? []
  const inside = (path: string) => files.filter(file => file.path === path || file.path.startsWith(`${path}/`))
  const areas = AREAS.map(area => ({ area, files: inside(area.path) })).filter(item => item.files.length)
  const initial = files.find(file => file.path === 'development/drafts/default/files/instruction.md') ?? representativeFile(files, '')
  return <section className="evaluator-console task-package">
    <div className="evaluator-head">
      <div><Package size={18} /><span><strong>{browser ? 'Task package' : 'What this task contains'}</strong><small>{browser ? 'Everything stored for this task. Select a file to read it.' : 'Each area of the task package, who sees it, and where to edit it.'}</small></span></div>
      <button className="button secondary compact" disabled={state.isFetching} onClick={() => void state.refetch()}><RefreshCw size={14} />Refresh</button>
    </div>
    {state.isPending && <p className="package-empty">Loading the task package…</p>}
    {state.error && <p className="inline-error">{state.error.message}</p>}
    {state.data && <>
      {cards && <div className="package-map">
        {areas.map(({ area, files: contents }) => {
          const target = representativeFile(files, area.path)
          const selection = area.path === AREAS[0].path && inputs.data
            ? ` · ${plural(inputs.data.recordingIds.length, 'recording')}${inputs.data.recordingMode === 'session' ? ' (complete sessions)' : ''}` : ''
          return <button key={area.path} type="button" className="package-area" disabled={!target && !onArea}
            onClick={() => onArea ? onArea(area.path, target?.path) : target && setSelected(target.path)}>
            <span className="package-area-title"><strong>{area.title}</strong>
              {area.audience === 'agent' && <span className="package-note agent">Given to the agent</span>}
              {area.audience === 'hidden' && <span className="package-note hidden">Hidden from agent</span>}
            </span>
            <span className="package-area-note">{area.note}</span>
            <span className="package-area-meta"><code>{area.path}</code>{area.unit ? area.unit(contents) : plural(contents.length, 'file')}{selection}</span>
          </button>
        })}
      </div>}
      {browser && <>
        {state.data.truncated && <p className="inline-error">The package has more files than the browser lists; open the folder on disk for the rest.</p>}
        <PackageBrowser files={files} selected={selected ?? initial?.path} onSelect={setSelected} describe={describe}
          fileUrl={(path, playback) => api.taskPackageFileUrl(taskId, path, playback)} emptyText="This task package has no files yet." />
      </>}
      <p className="package-root">Stored at <code>{state.data.root}</code></p>
    </>}
  </section>
}
