import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Bootstrap, TaskSummary, VideoProject } from '../types'
import VideoWorkspace from './VideoWorkspace'
import { harnessSettingsFixture } from '../test/harnessFixtures'
import { taskWorkflowsFixture } from '../test/taskWorkflowFixtures'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
  window.history.replaceState(null, '', '/')
})

const project = (taskId: string): VideoProject => ({
  taskId, name: taskId, engine: 'webgame', pluginId: 'youtube', sourceKind: 'url', sourceUrl: '', title: taskId,
  durationSeconds: 30, previewUrl: '', clip: null, prepared: false, processorId: '', referenceSettings: {},
  frameCount: 0, frames: [], brief: '', buildsExist: false, latestBuild: null,
})

function setup(items: VideoProject[], failure = false, agentState = () => ({ status: 'running', model: 'fixture', message: '', events: [], documents: [], errors: [], terminal: '' }), tasks: TaskSummary[] = []) {
  const harness = { pluginId: 'acpx', displayName: 'acpx', ready: true, models: [], options: [], agents: ['codex'], defaultAgent: 'codex', supportsGoalMode: true }
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input)
    if (init?.method === 'POST' && path.endsWith('/video-projects')) return new Response(JSON.stringify({ ...project('created'), footage: ['video_footage', 'recording_footage'] }), { status: 201 })
    if (init?.method === 'POST' && path.endsWith('/agent-builds')) return new Response(JSON.stringify({ detail: 'Build request recorded' }), { status: 409 })
    if (init?.method === 'DELETE') return new Response(JSON.stringify(failure ? { detail: 'Builder is still running' } : { taskId: items[0].taskId, deleted: true, archiveId: 'saved' }), { status: failure ? 409 : 200 })
    const body = path.endsWith('/harness-settings') ? harnessSettingsFixture
      : path.endsWith('/task-workflows') ? taskWorkflowsFixture
      : path.endsWith('/recording-library') ? { folder: '/tasks/recordings', warnings: [], recordings: [] }
      : path.endsWith('/checkpoints') ? { checkpoints: [], recordings: {} }
      : path.endsWith('/package') ? {}
      : path.includes('/development-inputs') ? { draftId: 'default', instruction: 'Recreate it', recordingIds: [], recordingMode: 'video', files: [], recordings: [] }
      : path.endsWith('/harnesses') ? [harness] : path.includes('/harnesses/') || path.endsWith('/probe') ? harness
      : path.endsWith('/agent-builds') ? [] : path.includes('-prompt') ? { prompt: 'Build from the analyzed evidence.' }
      : path.endsWith('/catalog') ? { sources: [], processors: [] }
      : path.endsWith('/video-agent') ? agentState()
        : items
    return new Response(JSON.stringify(body), { status: 200 })
  })
  vi.stubGlobal('fetch', fetcher)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const data = { counts: { videoProjects: 0 }, tasks } as Bootstrap
  render(<QueryClientProvider client={client}><VideoWorkspace data={data} onOpenTask={() => {}} onBuild={() => {}} /></QueryClientProvider>)
  return fetcher
}

describe('video project deletion', () => {
  it('requires confirmation and switches to the next project after success', async () => {
    const fetcher = setup([project('first'), project('second')])
    fireEvent.click(await screen.findByRole('button', { name: 'Delete project' }))
    let dialog = screen.getByRole('dialog', { name: 'Delete “first”?' })
    expect(dialog).toHaveTextContent('recovery folder')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(fetcher.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Delete project' }))
    dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete project' }))
    expect(await screen.findByRole('heading', { name: 'second' })).toBeVisible()
    expect(screen.queryByRole('option', { name: 'first' })).not.toBeInTheDocument()
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'DELETE')).toEqual([
      ['/api/video-projects/first', expect.objectContaining({ method: 'DELETE' })],
    ])
  })

  it('returns to project creation when the final project is deleted', async () => {
    setup([project('last')])
    fireEvent.click(await screen.findByRole('button', { name: 'Delete project' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete project' }))
    expect(await screen.findByRole('heading', { name: 'Turn gameplay video into a playable game.' })).toBeVisible()
  })

  it('keeps the project and displays a server rejection', async () => {
    setup([project('first')], true)
    fireEvent.click(await screen.findByRole('button', { name: 'Delete project' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete project' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Builder is still running')
    expect(screen.getByRole('heading', { name: 'first' })).toBeVisible()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('disables deletion while the Video Agent is running', async () => {
    setup([{ ...project('busy'), prepared: true }])
    const button = await screen.findByRole('button', { name: 'Delete project' })
    await waitFor(() => expect(button).toBeDisabled())
  })

  it('polls terminal output while running and keeps the final output visible', async () => {
    let state = { status: 'running', model: 'fixture', message: '', events: [], documents: [], errors: [], terminal: 'Starting worker' }
    setup([{ ...project('live'), prepared: true }], false, () => state)
    fireEvent.click(await screen.findByRole('tab', { name: 'Terminal output' }))
    expect(screen.getByRole('log', { name: 'Video Agent terminal output' })).toHaveTextContent('Starting worker')
    state = { ...state, terminal: 'Starting worker\nNew live output' }
    await waitFor(() => expect(screen.getByRole('log', { name: 'Video Agent terminal output' })).toHaveTextContent('New live output'), { timeout: 2500 })
    state = { ...state, status: 'failed', terminal: 'Retained final diagnostic' }
    await waitFor(() => expect(screen.getByText('Saved output')).toBeVisible(), { timeout: 2500 })
    expect(screen.getByRole('log', { name: 'Video Agent terminal output' })).toHaveTextContent('Retained final diagnostic')
  })
})

describe('video project restoration', () => {
  it('sends the analysis to the agent that opened the page', async () => {
    const fetcher = setup([{ ...project('configured'), prepared: true }], false, () => ({ status: 'not_started', model: '', message: '', events: [], documents: [], errors: [], terminal: '' }))
    expect(await screen.findByRole('checkbox', { name: 'Use official / community Wiki' })).not.toBeChecked()
    expect(screen.queryByRole('combobox', { name: 'Video Agent configuration' })).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: /Game name/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Send the analysis to your agent' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST')).toBe(true))
    const started = fetcher.mock.calls.find(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST')
    expect(started?.[1]?.body).toBeUndefined()
  })

  it('starts analysis with optional Wiki sources and the requested game version', async () => {
    const fetcher = setup([{ ...project('wiki'), prepared: true }], false, () => ({ status: 'not_started', model: '', message: '', events: [], documents: [], errors: [], terminal: '' }))
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Use official / community Wiki' }))
    fireEvent.change(screen.getByRole('textbox', { name: /Game name/ }), { target: { value: 'Sekiro' } })
    fireEvent.change(screen.getByRole('textbox', { name: /Game version/ }), { target: { value: '1.06 · PC' } })
    const urls = screen.getByRole('textbox', { name: /Wiki URLs/ })
    fireEvent.change(urls, { target: { value: 'https://game.example/wiki/Combat\n' } })
    expect(urls).toHaveValue('https://game.example/wiki/Combat\n')
    fireEvent.change(urls, { target: { value: 'https://game.example/wiki/Combat\n https://community.example/wiki/Boss \n' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: /Wiki page limit/ }), { target: { value: '24' } })
    const button = screen.getByRole('button', { name: 'Send the analysis to your agent' })
    await waitFor(() => expect(button).toBeEnabled())
    fireEvent.click(button)
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST')).toBe(true))
    const started = fetcher.mock.calls.find(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST')
    expect(JSON.parse(String(started?.[1]?.body))).toEqual({
      wiki: { enabled: true, game_name: 'Sekiro', game_version: '1.06 · PC', seed_urls: ['https://game.example/wiki/Combat', 'https://community.example/wiki/Boss'], max_pages: 24 },
    })
  })

  it('validates enabled Wiki settings and omits them when the option is turned off', async () => {
    const fetcher = setup([{ ...project('optional-wiki'), prepared: true }], false, () => ({ status: 'not_started', model: '', message: '', events: [], documents: [], errors: [], terminal: '' }))
    const checkbox = await screen.findByRole('checkbox', { name: 'Use official / community Wiki' })
    fireEvent.click(checkbox)
    fireEvent.change(screen.getByRole('spinbutton', { name: /Wiki page limit/ }), { target: { value: '101' } })
    const button = screen.getByRole('button', { name: 'Send the analysis to your agent' })
    expect(button).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('from 1 to 100')
    fireEvent.change(screen.getByRole('spinbutton', { name: /Wiki page limit/ }), { target: { value: '40' } })
    fireEvent.change(screen.getByRole('textbox', { name: /Wiki URLs/ }), { target: { value: 'file:///private/wiki' } })
    expect(button).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('http:// or https://')
    fireEvent.click(checkbox)
    await waitFor(() => expect(button).toBeEnabled())
    fireEvent.click(button)
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST')).toBe(true))
    const started = fetcher.mock.calls.find(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST')
    expect(started?.[1]?.body).toBeUndefined()
  })

  it('restores saved Wiki coverage and resumes without replacing the source settings', async () => {
    const fetcher = setup([{ ...project('retained-wiki'), prepared: true }], false, () => ({
      status: 'failed', model: 'retained-model', message: '', events: [], documents: [], errors: [], terminal: '',
      wiki: { enabled: true, game_name: 'Sekiro', game_version: '1.06', seed_urls: ['https://game.example/wiki/Combat'], max_pages: 2 },
      wikiStatus: {
        sourceCount: 2, readCompleteCount: 1, limitReached: true, manifestUrl: '/api/wiki/manifest',
        sources: [{ id: 'one', title: 'Combat', url: 'https://game.example/wiki/Combat', read_complete: true, artifactUrl: '/api/wiki/sources/one' }, { id: 'two', title: 'Boss', url: 'https://game.example/wiki/Boss', read_complete: false }],
        failures: [{ url: 'https://game.example/wiki/Equipment', error: 'Blocked by site' }],
      },
    }))
    const summary = await screen.findByRole('region', { name: 'Retained Wiki research' })
    expect(summary).toHaveTextContent('Sekiro · 1.06 · Up to 2 pages')
    expect(summary).toHaveTextContent('1 of 2 sources fully read · 1 incomplete · 1 failed request')
    expect(summary).toHaveTextContent('Settings are fixed for this analysis; use a new video project to change them.')
    expect(summary).toHaveTextContent('Page limit reached; coverage is partial.')
    fireEvent.click(within(summary).getByText('Source coverage'))
    expect(within(summary).getByText('Request failed: Blocked by site')).toBeVisible()
    expect(summary).toHaveTextContent('Past failures are kept here even if a later retry succeeded.')
    expect(within(summary).getByRole('link', { name: 'Combat · snapshot' })).toHaveAttribute('href', '/api/wiki/sources/one')
    expect(within(summary).getByRole('link', { name: 'Source manifest' })).toHaveAttribute('href', '/api/wiki/manifest')
    expect(screen.queryByRole('checkbox', { name: 'Use official / community Wiki' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Resume analysis' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST' && init.body === undefined)).toBe(true))
  })

  it('reports an unreadable saved Wiki status without presenting empty coverage as successful', async () => {
    setup([{ ...project('invalid-wiki'), prepared: true }], false, () => ({
      status: 'failed', model: 'retained-model', message: '', events: [], documents: [], errors: [], terminal: '',
      wiki: { enabled: true, game_name: 'Sekiro', game_version: '', seed_urls: [], max_pages: 40 },
      wikiStatus: { status: 'error', error: 'Wiki manifest could not be read', sourceCount: 0, readCompleteCount: 0, sources: [], failures: [], manifestUrl: null },
    }))
    const summary = await screen.findByRole('region', { name: 'Retained Wiki research' })
    expect(within(summary).getByRole('alert')).toHaveTextContent('Wiki manifest could not be read')
    expect(summary).not.toHaveTextContent('0 of 0 sources fully read')
    expect(within(summary).queryByRole('link', { name: 'Source manifest' })).not.toBeInTheDocument()
  })

  it('resumes a stopped analysis without replacing its saved configuration', async () => {
    const fetcher = setup([{ ...project('retained'), prepared: true }], false, () => ({ status: 'failed', model: 'retained-model', message: '', events: [], documents: [], errors: [], terminal: '' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Resume analysis' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/video-agent') && init?.method === 'POST' && init.body === undefined)).toBe(true))
    expect(screen.queryByRole('combobox', { name: 'Video Agent configuration' })).not.toBeInTheDocument()
  })

  it('automatically unlocks Build on completion and restores it without starting another analysis', async () => {
    let state = { status: 'running', builderReady: false, goalStatus: '', model: 'fixture', message: '', events: [], documents: [], errors: [], terminal: '' }
    const fetcher = setup([{ ...project('latest'), prepared: true }], false, () => state)
    await screen.findByText('Your agent is analyzing')
    state = { ...state, status: 'completed', builderReady: true, goalStatus: 'complete' }
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send the build to your agent' })).toBeEnabled(), { timeout: 2500 })
    expect(fetcher.mock.calls.every(([url, init]) => String(url).endsWith('/probe') || !init?.method || init.method === 'GET')).toBe(true)
    cleanup()
    const reloaded = setup([{ ...project('latest'), prepared: true }], false, () => state)
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send the build to your agent' })).toBeEnabled())
    expect(reloaded.mock.calls.every(([url, init]) => String(url).endsWith('/probe') || !init?.method || init.method === 'GET')).toBe(true)
  })

  it('shows the contract audit of a finished analysis', async () => {
    const contractAudit = {
      state: 'done', message: '', reviewed: true, counts: { clear: 2, weak: 1, not_visible: 1, unreviewed: 0 },
      notVisible: ['visual.tbug.hair_color'], weak: 1, citesNoFrames: 1, fragile: [], excludedFromGate: 1,
      attainability: 'no_input_trace', fidelity: null,
    }
    setup([{ ...project('audited'), prepared: true }], false, () => ({ status: 'completed', builderReady: true, goalStatus: 'complete', model: 'fixture', message: '', events: [], documents: [], errors: [], terminal: '', contractAudit }))
    expect(await screen.findByLabelText('Contract audit')).toHaveTextContent('Informational, outside the completion target: visual.tbug.hair_color')
  })

  it('restores the selected project after remount and when returning without a project URL', async () => {
    setup([project('first'), project('latest')])
    fireEvent.change(await screen.findByLabelText('Task'), { target: { value: 'latest' } })
    expect(await screen.findByRole('heading', { name: 'latest' })).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('project')).toBe('latest')
    cleanup()
    setup([project('first'), project('latest')])
    expect(await screen.findByRole('heading', { name: 'latest' })).toBeVisible()
    cleanup()
    window.history.replaceState(null, '', '/?workspace=video')
    setup([project('first'), project('latest')])
    expect(await screen.findByRole('heading', { name: 'latest' })).toBeVisible()
  })

  it('prefers the linked project over the remembered selection', async () => {
    window.localStorage.setItem('gamedevbench.videoProject', 'first')
    window.history.replaceState(null, '', '/?workspace=video&project=latest')
    setup([project('first'), project('latest')])
    expect(await screen.findByRole('heading', { name: 'latest' })).toBeVisible()
  })

  it('recovers when a remembered project has been deleted', async () => {
    window.history.replaceState(null, '', '/?workspace=video&project=deleted')
    setup([project('remaining')])
    expect(await screen.findByRole('heading', { name: 'remaining' })).toBeVisible()
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('project')).toBe('remaining'))
  })
})

const recordingTask = { taskId: 'recorded', name: 'Recorded game', sourceKind: 'recordings', engine: 'webgame', instruction: '', isValid: true,
  validationErrorCount: 0, currentStep: 'recordings', progressPercent: 0, runCount: 0, latestRun: null } as TaskSummary
const analyzed = () => ({ status: 'completed', builderReady: true, goalStatus: 'complete', model: 'fixture', message: '', events: [], documents: [], errors: [], terminal: '' })
const buildBodies = (fetcher: ReturnType<typeof setup>) => fetcher.mock.calls
  .filter(([url, init]) => String(url).endsWith('/agent-builds') && init?.method === 'POST')
  .map(([, init]) => JSON.parse(String(init?.body)))

describe('task workflow configurations', () => {
  it('chooses the creation form from the configuration footage', async () => {
    setup([])
    const configuration = await screen.findByRole('combobox', { name: 'Task workflow configuration' })
    expect(configuration).toHaveValue('video-to-game')
    const video = screen.getByRole('checkbox', { name: /Video footage/ })
    const recordings = screen.getByRole('checkbox', { name: /Recording footage/ })
    expect(video).toBeChecked()
    expect(video).toBeDisabled()
    expect(recordings).not.toBeChecked()
    expect(screen.getByRole('heading', { name: 'Turn gameplay video into a playable game.' })).toBeVisible()
    fireEvent.change(configuration, { target: { value: 'recording-to-game' } })
    expect(recordings).toBeChecked()
    expect(video).not.toBeChecked()
    expect(screen.getByText('Create a task from recordings')).toBeVisible()
    fireEvent.change(configuration, { target: { value: 'video-to-game' } })
    expect(screen.getByRole('heading', { name: 'Turn gameplay video into a playable game.' })).toBeVisible()
  })

  it('opens a video that recordings follow in the same task', async () => {
    const fetcher = setup([])
    fireEvent.click(await screen.findByRole('checkbox', { name: /Recording footage/ }))
    expect(screen.getByRole('combobox', { name: 'Task workflow configuration' })).toHaveValue('custom')
    expect(screen.getByRole('heading', { name: 'Turn gameplay video into a playable game.' })).toBeVisible()
    fireEvent.change(screen.getByLabelText('Project name'), { target: { value: 'Racer' } })
    fireEvent.change(screen.getByLabelText('Video URL'), { target: { value: 'https://youtu.be/example' } })
    fireEvent.click(screen.getByRole('button', { name: 'Open video' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/video-projects') && init?.method === 'POST')).toBe(true))
    const opened = fetcher.mock.calls.find(([url, init]) => String(url).endsWith('/video-projects') && init?.method === 'POST')
    expect(JSON.parse(String(opened?.[1]?.body))).toMatchObject({ name: 'Racer', engine: 'webgame', recording_footage: true })
    expect(await screen.findByText('Prepare the reference first')).toBeVisible()
  })

  it('keeps a video without recording footage free of recording steps', async () => {
    const fetcher = setup([{ ...project('plain'), prepared: true }], false, analyzed)
    await screen.findByRole('heading', { name: 'plain' })
    expect(screen.queryByText('Recording footage')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send the build to your agent' })).toBeEnabled(), { timeout: 2500 })
    expect(fetcher.mock.calls.some(([url]) => String(url).includes('/recording-library'))).toBe(false)
  })

  it('shows recording footage after the video steps of a prepared video', async () => {
    setup([{ ...project('both'), prepared: true, footage: ['video_footage', 'recording_footage'] }], false, analyzed)
    expect(await screen.findByText('Recording footage')).toBeVisible()
    for (const tab of ['Overview', 'Recordings', 'Agent inputs', 'Entrances']) expect(screen.getByRole('tab', { name: tab })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send the build to your agent' })).toBeEnabled(), { timeout: 2500 })
    expect(screen.getByRole('combobox', { name: 'Task workflow configuration' })).toHaveValue('custom')
    expect(screen.getByRole('checkbox', { name: /Build from task inputs/ })).toBeChecked()
  })

  it('lists recording tasks beside video projects', async () => {
    setup([project('clip')], false, undefined, [recordingTask])
    const switcher = await screen.findByRole('combobox', { name: 'Task' })
    expect(within(switcher).getByRole('group', { name: 'Video footage' })).toHaveTextContent('clip')
    expect(within(switcher).getByRole('group', { name: 'Recording footage' })).toHaveTextContent('Recorded game')
  })

  it('builds from task inputs by default and from the development package when unchecked', async () => {
    const fetcher = setup([{ ...project('analyzed'), prepared: true }], false, analyzed)
    const build = await screen.findByRole('button', { name: 'Send the build to your agent' })
    await waitFor(() => expect(build).toBeEnabled(), { timeout: 2500 })
    expect(screen.getByRole('combobox', { name: 'Task workflow configuration' })).toHaveValue('video-to-game')
    expect(screen.getByRole('option', { name: 'Recording to Game' })).toBeDisabled()
    fireEvent.click(build)
    await waitFor(() => expect(buildBodies(fetcher)).toHaveLength(1))
    expect(buildBodies(fetcher)[0]).not.toHaveProperty('development_draft')

    fireEvent.click(screen.getByRole('checkbox', { name: /Build from task inputs/ }))
    expect(screen.getByRole('combobox', { name: 'Task workflow configuration' })).toHaveValue('custom')
    expect(screen.queryByLabelText('Agent system prompt')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send the build to your agent' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Send the build to your agent' }))
    await waitFor(() => expect(buildBodies(fetcher)).toHaveLength(2))
    expect(buildBodies(fetcher)[1]).toMatchObject({ development_draft: 'default' })
  })
})
