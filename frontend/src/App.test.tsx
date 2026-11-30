import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import App from './App'
import { harnessSettingsFixture } from './test/harnessFixtures'
import { taskWorkflowsFixture } from './test/taskWorkflowFixtures'

const emptyWorkspace = {
  product: { name: 'GameDevBench', mode: 'Local workspace' },
  counts: {
    tasks: 0,
    validTasks: 0,
    runs: 0,
    repositories: 3,
    videoProjects: 2,
  },
  tasks: [],
  recentRuns: [],
}

const taskSummary = {
  taskId: 'fixture-game',
  name: 'Fixture game',
  engine: 'webgame',
  instruction: 'Recreate the visible behavior.',
  isValid: false,
  validationErrorCount: 1,
  currentStep: 'hidden_evaluation',
  progressPercent: 63,
  runCount: 0,
  latestRun: null,
}

const evaluatorWorkspace = {
  ...emptyWorkspace,
  counts: { ...emptyWorkspace.counts, tasks: 1 },
  tasks: [taskSummary],
}

const taskDetail = {
  ...taskSummary,
  validationErrors: ['Evaluator approval is required.'],
  workflow: {
    task_identity: 'fixture-game',
    progress_fraction: 0.63,
    progressPercent: 63,
    current_step: 'hidden_evaluation',
    steps: [{ key: 'hidden_evaluation', label: 'Author hidden evaluation', status: 'ready', action: 'Author evaluator', artifact: null, detail: null }],
    primary_action: null,
    resume_action: null,
    source_card: {},
    reference_card: {},
    safe_metrics: {},
    safe_artifact_links: [],
  },
  runs: [],
  evidence: { testCount: 1, trajectoryCount: 0, hasInstruction: true },
}

describe('GameDevBench shell', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/')
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify(emptyWorkspace), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    window.localStorage.clear()
  })

  it('offers only the video, build and built-games pages, with no agent settings', async () => {
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><App /></QueryClientProvider>)
    const navigation = await screen.findByRole('navigation', { name: 'Workspaces' })
    const labels = within(navigation).getAllByRole('button').map(button => button.getAttribute('aria-label'))
    expect(labels).toEqual(['Video to Game', 'Build', 'Built games'])
    expect(screen.queryByRole('button', { name: /Harness|Evaluation|Statistics|Batch|NitroGen|Repo to Game/ })).not.toBeInTheDocument()
  })

  it('separates the Build page from saved experiments and supports its URL', async () => {
    window.history.replaceState(null, '', '/?workspace=build')
    vi.stubGlobal('fetch', vi.fn(async (input) => new Response(JSON.stringify(
      String(input).endsWith('/bootstrap') ? emptyWorkspace : [],
    ))))
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><App /></QueryClientProvider>)
    expect(await screen.findByLabelText('New development experiment')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute('aria-current', 'page')
    fireEvent.click(screen.getByRole('button', { name: 'Built games' }))
    expect(await screen.findByRole('heading', { name: 'No built games yet' })).toBeVisible()
    expect(screen.queryByLabelText('New development experiment')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Build' }))
    expect(await screen.findByLabelText('New development experiment')).toBeVisible()
  })

  it('opens gameplay-video intake with a usable source workflow', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      const body = url.includes('/api/video-projects/catalog')
        ? {
            sources: [
              { pluginId: 'youtube', displayName: 'YouTube', inputKinds: ['url'], options: [] },
              { pluginId: 'upload_mp4', displayName: 'Uploaded video', inputKinds: ['upload'], options: [] },
            ],
            processors: [{ pluginId: 'ffmpeg_frames_v1', displayName: 'FFmpeg frames', samplingStrategies: ['uniform'], options: [] }],
          }
        : url.endsWith('/api/video-projects')
          ? []
          : url.endsWith('/task-workflows') ? taskWorkflowsFixture : emptyWorkspace
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(<QueryClientProvider client={queryClient}><App /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: 'Video to Game' }))

    expect(await screen.findByRole('heading', { name: 'Turn gameplay video into a playable game.' })).toBeVisible()
    expect(await screen.findByRole('combobox', { name: 'Task workflow configuration' })).toHaveValue('video-to-game')
    expect(screen.queryByLabelText('Target runtime')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Project name'), { target: { value: 'Neon racer' } })
    fireEvent.change(screen.getByLabelText('Video URL'), { target: { value: 'https://youtu.be/example' } })
    expect(screen.getByRole('button', { name: 'Open video' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Upload video' }))
    expect(screen.getByLabelText('Gameplay video')).toHaveAttribute('accept', 'video/*,.mp4,.webm,.mkv,.mov,.m4v,.avi,.wmv,.flv,.mpg,.mpeg,.ts,.mts,.m2ts,.ogv,.3gp')
  })

  it('prioritizes playable games and can restart an expired preview', async () => {
    const run = {
      taskId: 'pvz-game', runId: 'run-2', status: 'agent_complete', agent: 'codex', score: 0.92,
      startedAt: '2026-09-04T09:00:00Z', finishedAt: '2026-09-04T09:15:00Z',
    }
    const failedRun = { ...run, taskId: 'old-game', runId: 'run-1', status: 'failed', score: 0 }
    const detail = {
      ...run,
      taskName: 'Plants vs. Zombies', mode: 'lite', actionable: false, finalized: false,
      scores: { overall: 0.92, tests: 1, trajectories: 0.84, components: {} },
      tests: [], trajectories: [], diagnostics: [], artifacts: [],
      play: { status: 'failed', active: false, viewerUrl: '', error: 'candidate preview process exited' },
    }
    const runningDetail = { ...detail, play: { status: 'running', active: true, viewerUrl: 'http://127.0.0.1:59999/index.html', error: '' } }
    const buildHistory = [{
      historyId: 'threejs-mrdoob-Starter-Kit-Racing-benchmark', taskId: 'threejs-mrdoob-Starter-Kit-Racing',
      name: 'Starter-Kit-Racing', repository: 'mrdoob/Starter-Kit-Racing', sourceUrl: 'https://github.com/mrdoob/Starter-Kit-Racing',
      status: 'artifacts_missing', message: 'The retained artifacts are missing.', updatedAt: '2026-09-03T23:55:28Z',
    }]
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const body = url.endsWith('/api/runs') ? [run, failedRun]
        : url.endsWith('/api/build-history') ? buildHistory
        : url.endsWith('/play') && init?.method === 'POST' ? runningDetail
          : url.includes('/api/runs/pvz-game/run-2') ? detail
            : { ...emptyWorkspace, counts: { ...emptyWorkspace.counts, runs: 2 }, tasks: [{ ...taskSummary, taskId: 'pvz-game', name: 'Plants vs. Zombies' }] }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    window.history.replaceState(null, '', '/?workspace=experiments')
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(<QueryClientProvider client={queryClient}><App /></QueryClientProvider>)

    expect(await screen.findByRole('heading', { name: 'Plants vs. Zombies' })).toBeVisible()
    expect(screen.queryByText('Old game')).not.toBeInTheDocument()
    const retry = await screen.findByRole('button', { name: 'Retry preview' })
    expect(retry).toBeEnabled()
    fireEvent.click(retry)
    expect(await screen.findByTitle('Plants vs. Zombies candidate preview')).toHaveAttribute('src', 'http://127.0.0.1:59999/index.html')
    fireEvent.click(screen.getByRole('button', { name: /Build history/ }))
    expect(await screen.findByRole('heading', { name: 'Starter-Kit-Racing' })).toBeVisible()
    expect(screen.getByText(/playable files are missing/)).toBeVisible()
  })

  it('preserves a video project deep link while the shell loads', async () => {
    window.history.replaceState(null, '', '/?workspace=video&project=latest')
    const items = ['first', 'latest'].map(taskId => ({
      taskId, name: taskId, engine: 'webgame', pluginId: 'youtube', sourceKind: 'url', sourceUrl: '', title: taskId,
      durationSeconds: 30, previewUrl: '', clip: null, prepared: false, processorId: '', referenceSettings: {},
      frameCount: 0, frames: [], brief: '', buildsExist: false, latestBuild: null,
    }))
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input)
      const body = path.endsWith('/video-projects') ? items : path.endsWith('/catalog') ? { sources: [], processors: [] }
        : path.endsWith('/harness-settings') ? harnessSettingsFixture : evaluatorWorkspace
      return new Response(JSON.stringify(body))
    }))
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><App /></QueryClientProvider>)
    expect(await screen.findByRole('heading', { name: 'latest' })).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('project')).toBe('latest')
  })

})
