import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { DevelopmentInputs, TaskSummary } from '../types'
import BuildWorkspace from './BuildWorkspace'
import { harnessSettingsFixture } from '../test/harnessFixtures'
import { taskWorkflowsFixture } from '../test/taskWorkflowFixtures'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const summary = (taskId: string, source: Partial<TaskSummary>) => ({
  taskId, name: taskId, engine: 'webgame', instruction: '', isValid: true, validationErrorCount: 0,
  currentStep: 'build', progressPercent: 0, runCount: 0, latestRun: null, ...source,
}) as TaskSummary

function setup(task: TaskSummary, saved?: DevelopmentInputs) {
  const harness = { pluginId: 'acpx', displayName: 'acpx', ready: true, models: [], options: [], agents: ['codex'], defaultAgent: 'codex', supportsGoalMode: true }
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input)
    if (init?.method === 'POST' && path.endsWith('/agent-builds')) return new Response(JSON.stringify({ detail: 'Build request recorded' }), { status: 409 })
    const body = path.endsWith('/harness-settings') ? harnessSettingsFixture
      : path.endsWith('/task-workflows') ? taskWorkflowsFixture
      : path.endsWith('/development-drafts') ? saved ? [{draftId: saved.draftId, name: saved.name}] : []
      : path.includes('/development-inputs') ? saved ?? { draftId: 'default', instruction: 'Recreate it', recordingIds: [], recordingMode: 'video', files: [], recordings: [] }
      : path.endsWith('/harnesses') ? [harness] : path.endsWith('/probe') ? harness
      : path.includes('-prompt') ? { prompt: 'Build it.' } : []
    return new Response(JSON.stringify(body), { status: 200 })
  })
  vi.stubGlobal('fetch', fetcher)
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <BuildWorkspace tasks={[task]} selection={{ taskId: task.taskId, draftId: saved?.draftId }} onSelect={() => {}} />
  </QueryClientProvider>)
  return fetcher
}

describe('Build page task workflow', () => {
  it('reopens a named build task with its saved workflow settings', async () => {
    const fetcher = setup(summary('recorded', { sourceKind: 'recordings', footage: ['recording_footage'] }), {
      draftId: 'without-tripo', name: 'Street Fighter 6 without tripo ai', instruction: 'Recreate it',
      recordingIds: [], files: [], recordings: [], buildOptions: {
        configuration_id: 'builder-codex', features: ['replay_tools', 'align_videos'],
        completion_threshold_percent: 90, timeout_seconds: 1800,
      },
    })
    expect(await screen.findByRole('heading', { name: 'Street Fighter 6 without tripo ai' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Saved build task' })).toHaveValue('without-tripo')
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /^Align videos/ })).toBeChecked())
    expect(screen.getByRole('checkbox', { name: /^Replay comparison tools/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /^Tripo 3D assets/ })).not.toBeChecked()
    await waitFor(() => expect(screen.getByLabelText('Requirement pass target (%)')).toHaveValue(90))
    expect(screen.queryByLabelText('Inactivity timeout (minutes)')).not.toBeInTheDocument()
    const start = screen.getByRole('button', { name: 'Send the build to your agent' })
    await waitFor(() => expect(start).toBeEnabled())
    fireEvent.click(start)
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/agent-builds') && init?.method === 'POST')).toBe(true))
    const request = fetcher.mock.calls.find(([url, init]) => String(url).endsWith('/agent-builds') && init?.method === 'POST')
    expect(JSON.parse(String(request?.[1]?.body))).toMatchObject({
      development_draft: 'without-tripo',
      features: ['replay_tools', 'align_videos'], completion_threshold_percent: 90,
    })
  })

  it('keeps recording tasks on the development package', async () => {
    const fetcher = setup(summary('recorded', { sourceKind: 'recordings', footage: ['recording_footage'] }))
    expect(await screen.findByRole('combobox', { name: 'Task workflow configuration' })).toHaveValue('recording-to-game')
    const taskInputs = screen.getByRole('checkbox', { name: /Build from task inputs/ })
    expect(taskInputs).not.toBeChecked()
    expect(taskInputs).toBeDisabled()
    const build = screen.getByRole('button', { name: 'Send the build to your agent' })
    await waitFor(() => expect(build).toBeEnabled())
    fireEvent.click(build)
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/agent-builds') && init?.method === 'POST')).toBe(true))
    const started = fetcher.mock.calls.find(([url, init]) => String(url).endsWith('/agent-builds') && init?.method === 'POST')
    expect(JSON.parse(String(started?.[1]?.body))).toMatchObject({ development_draft: 'default' })
  })

  it('leaves repository tasks without a task workflow', async () => {
    setup(summary('repository', { sourceKind: '', footage: [] }))
    expect(await screen.findByRole('button', { name: 'Send the build to your agent' })).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Task workflow configuration' })).not.toBeInTheDocument()
  })
})
