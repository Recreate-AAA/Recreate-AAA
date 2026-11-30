import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bot, FlaskConical, Gamepad2, Library, Menu, MonitorPlay, X } from 'lucide-react'
import { api } from './api'
import type { Bootstrap, WorkspaceId } from './types'
import type { BuildSelection } from './workspaces/BuildWorkspace'
import { LoadingState, ErrorState } from './components/feedback'
import { lazy, Suspense } from 'react'
import { useFocusScope } from './components/useFocusScope'
import { WorkspaceBoundary } from './components/WorkspaceBoundary'

const BuildWorkspace = lazy(() => import('./workspaces/BuildWorkspace'))
const ExperimentsWorkspace = lazy(() => import('./workspaces/ExperimentsWorkspace'))
const VideoWorkspace = lazy(() => import('./workspaces/VideoWorkspace'))

// RecreateAAA's frontend: the pipeline's pages for a video, its builds and the games they made. Every button that
// starts work sends it to the agent of the conversation that opened this page; there is no other agent.
const workspaceCopy: Record<WorkspaceId, { label: string; summary: string }> = {
  video: {
    label: 'Video to Game',
    summary: 'Turn any gameplay video, or recordings with input traces, into a AAA-quality game that is playable on the web.',
  },
  build: {
    label: 'Build',
    summary: 'Choose development inputs and have your agent build the game.',
  },
  experiments: {
    label: 'Built games',
    summary: 'Play the games your builds made, and inspect their results, build logs and files.',
  },
}

function fromLocation(): { workspace: WorkspaceId } {
  const workspace = new URLSearchParams(window.location.search).get('workspace')
  return { workspace: workspace === 'build' || workspace === 'experiments' ? workspace : 'video' }
}

function App() {
  const initial = fromLocation()
  const [workspace, setWorkspace] = useState<WorkspaceId>(initial.workspace)
  const [buildSelection, setBuildSelection] = useState<BuildSelection>({ taskId: '' })
  const [railOpen, setRailOpen] = useState(false)
  const bootstrap = useQuery({ queryKey: ['bootstrap'], queryFn: api.bootstrap })

  useEffect(() => {
    const params = new URLSearchParams()
    if (workspace !== 'video') params.set('workspace', workspace)
    const videoProject = new URLSearchParams(window.location.search).get('project')
    if (workspace === 'video' && videoProject) params.set('project', videoProject)
    const query = params.toString()
    window.history.replaceState(null, '', query ? `?${query}` : window.location.pathname)
  }, [workspace])

  const chooseWorkspace = (next: WorkspaceId) => {
    setWorkspace(next)
    setRailOpen(false)
  }

  return (
    <div className="app-frame">
      <Rail data={bootstrap.data} active={workspace} open={railOpen} onClose={() => setRailOpen(false)} onSelect={chooseWorkspace} />
      <a className="skip-link" href="#workspace-content">Skip to workspace</a>
      <main className="app-main" id="workspace-content" tabIndex={-1}>
        <header className="topbar">
          <button className="icon-button mobile-menu" onClick={() => setRailOpen(true)} aria-label="Open navigation">
            <Menu size={20} />
          </button>
          <div className="topbar-title">
            <span>{workspaceCopy[workspace].label}</span>
            <p>{workspaceCopy[workspace].summary}</p>
          </div>
          <div className="topbar-actions">
            <span role="status" className={`service-state ${bootstrap.isError ? 'fault' : bootstrap.isPending ? 'connecting' : ''}`}>
              <i /> {bootstrap.isError ? 'Runtime unavailable' : bootstrap.isPending ? 'Connecting' : 'Your agent'}
            </span>
          </div>
        </header>

        {bootstrap.isPending && <LoadingState />}
        {bootstrap.isError && <ErrorState error={bootstrap.error} onRetry={() => bootstrap.refetch()} />}
        <WorkspaceBoundary key={workspace}><Suspense fallback={<LoadingState />}>
        {bootstrap.data && workspace === 'build' && <BuildWorkspace tasks={bootstrap.data.tasks} selection={buildSelection} onSelect={setBuildSelection} />}
        {bootstrap.data && workspace === 'experiments' && (
          <ExperimentsWorkspace
            tasks={bootstrap.data.tasks}
            onOpenBuild={(selection) => { setBuildSelection(selection); chooseWorkspace('build') }}
            onRecover={() => chooseWorkspace('video')}
          />
        )}
        {bootstrap.data && workspace === 'video' && (
          <VideoWorkspace
            data={bootstrap.data}
            initialTaskId={null}
            onBuild={(taskId) => { setBuildSelection({ taskId }); chooseWorkspace('build') }}
            onOpenTask={() => chooseWorkspace('video')}
          />
        )}
        </Suspense></WorkspaceBoundary>
      </main>
    </div>
  )
}

function Rail({
  data,
  active,
  open,
  onClose,
  onSelect,
}: {
  data?: Bootstrap
  active: WorkspaceId
  open: boolean
  onClose: () => void
  onSelect: (workspace: WorkspaceId) => void
}) {
  const railRef = useFocusScope(open, onClose)
  const createItems: { id: WorkspaceId; icon: typeof Library; note: string }[] = [
    { id: 'video', icon: MonitorPlay, note: 'Start from a video or recordings' },
    { id: 'build', icon: Bot, note: 'Create and continue builds' },
  ]
  const libraryItem = { id: 'experiments' as WorkspaceId, icon: FlaskConical, note: 'Play and inspect builds' }
  const renderItem = ({ id, icon: Icon, note }: { id: WorkspaceId; icon: typeof Library; note: string }, primary = false) => (
    <button key={id} className={`${active === id ? 'active ' : ''}${primary ? 'primary-entry' : 'utility-entry'}`} onClick={() => onSelect(id)} aria-label={workspaceCopy[id].label} aria-current={active === id ? 'page' : undefined}>
      <Icon size={primary ? 19 : 17} />
      <span><strong>{workspaceCopy[id].label}</strong><small>{note}</small></span>
      {id === 'experiments' && data && <em>{data.counts.runs}</em>}
    </button>
  )
  return (
    <>
      {open && <button className="rail-scrim" onClick={onClose} aria-label="Close navigation" />}
      <aside ref={railRef} className={`rail ${open ? 'open' : ''}`} role={open ? 'dialog' : undefined} aria-modal={open || undefined} aria-label="Workspace navigation">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true"><Gamepad2 size={20} /></div>
          <div><strong>RecreateAAA</strong><span>Your agent builds. You watch.</span></div>
          <button className="icon-button rail-close" onClick={onClose} aria-label="Close navigation"><X size={18} /></button>
        </div>
        <nav aria-label="Workspaces">
          <span className="rail-section-label">Create</span>
          {createItems.map((item) => renderItem(item, true))}
          <span className="rail-section-label library-label">Library</span>
          {renderItem(libraryItem)}
        </nav>
        <div className="rail-readout">
          <div><span>Videos</span><strong>{data?.counts.videoProjects ?? '—'}</strong></div>
          <div><span>Builds</span><strong>{data?.counts.runs ?? '—'}</strong></div>
        </div>
        <div className="rail-foot"><i /> Work goes to the agent that opened this page</div>
      </aside>
    </>
  )
}

export default App
