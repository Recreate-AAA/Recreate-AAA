import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ExperimentsWorkspace from './ExperimentsWorkspace'
import { DeleteConfirmation } from '../components/DeleteConfirmation'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function setup(ids: string[], { fail = false, history = false, active = false } = {}, onOpenBuild = vi.fn(), client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  const runs = ids.map((runId) => ({ taskId: 'game', runId, displayName: runId, status: 'agent_complete', agent: 'fixture', score: 0, startedAt: '', finishedAt: '' }))
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (init?.method === 'DELETE') return new Response(JSON.stringify(fail ? { detail: 'The worker is still running' } : { deleted: true }), { status: fail ? 409 : 200 })
    if (url.endsWith('/api/runs')) return new Response(JSON.stringify(runs))
    if (url.includes('/development-inputs') && init?.method === 'POST') return new Response(JSON.stringify({ draftId: 'copied-draft' }))
    if (url.endsWith('/api/build-history')) return new Response(JSON.stringify(history ? [{ historyId: 'old-benchmark', taskId: 'old', name: 'Old build', repository: 'a/b', sourceUrl: '', status: 'artifacts_missing', message: '', updatedAt: '' }] : []))
    const run = runs.find((item) => url.endsWith(`/${item.runId}`))
    return new Response(JSON.stringify(run ? { ...run, taskName: run.runId, mode: 'lite', actionable: false, finalized: false,
      scores: { overall: 0, tests: 0, trajectories: 0, components: {} }, tests: [], trajectories: [], diagnostics: [], artifacts: [],
      play: { status: active ? 'running' : 'ready', active, viewerUrl: '', error: '' } } : {}))
  })
  vi.stubGlobal('fetch', fetcher)
  render(<QueryClientProvider client={client}><ExperimentsWorkspace tasks={[]} onRecover={() => {}} onOpenBuild={onOpenBuild} /></QueryClientProvider>)
  return fetcher
}

describe('experiment deletion', () => {
  it('opens the selected conversation or duplicated inputs in Build', async () => {
    const onOpenBuild = vi.fn()
    setup(['first'], {}, onOpenBuild)
    fireEvent.click(await screen.findByRole('button', { name: 'Open selected build conversation' }))
    expect(onOpenBuild).toHaveBeenCalledWith({ taskId: 'game', runId: 'first' })
    fireEvent.click(screen.getByRole('button', { name: 'Duplicate inputs from the selected experiment' }))
    await vi.waitFor(() => expect(onOpenBuild).toHaveBeenCalledWith({ taskId: 'game', draftId: 'copied-draft' }))
  })
  it('confirms the selected attempt and switches to its sibling after deletion', async () => {
    const fetcher = setup(['first', 'second'])
    fireEvent.click(await screen.findByRole('button', { name: 'Delete experiment' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete “first”?' })
    expect(dialog).toHaveTextContent('project and other attempts will remain')
    expect(dialog).toHaveTextContent('build conversation is deleted too, unless the conversation still holds another attempt')
    expect(dialog).not.toHaveTextContent('Files are retained')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(fetcher.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Delete experiment' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete experiment' }))
    expect(await screen.findByRole('heading', { name: 'second' })).toBeVisible()
    expect(screen.queryByRole('heading', { name: 'first' })).not.toBeInTheDocument()
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'DELETE')[0][0]).toBe('/api/runs/game/first')
  })

  it('drops the cached build conversations of the deleted experiment\'s task', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(['agent-builds', 'game'], [{ jobId: 'job-of-first' }])
    client.setQueryData(['agent-builds', 'other-game'], [{ jobId: 'unrelated' }])
    setup(['first', 'second'], {}, vi.fn(), client)
    fireEvent.click(await screen.findByRole('button', { name: 'Delete experiment' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete experiment' }))
    expect(await screen.findByRole('heading', { name: 'second' })).toBeVisible()
    // Build selects a conversation from the first list it receives, so the cached list must be gone, not just stale.
    expect(client.getQueryData(['agent-builds', 'game'])).toBeUndefined()
    expect(client.getQueryData(['agent-builds', 'other-game'])).toEqual([{ jobId: 'unrelated' }])
  })

  it('keeps the retained-files note on deletions that archive instead', () => {
    render(<DeleteConfirmation title="Delete project?" description="Kept in the recovery folder." confirmLabel="Delete project" pending={false} error={null} onCancel={() => {}} onConfirm={() => {}} />)
    expect(screen.getByRole('dialog')).toHaveTextContent('Files are retained; this does not free disk space.')
  })

  it('shows the empty state after deleting the last attempt', async () => {
    setup(['last'])
    fireEvent.click(await screen.findByRole('button', { name: 'Delete experiment' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete experiment' }))
    expect(await screen.findByRole('heading', { name: 'No built games yet' })).toBeVisible()
  })

  it('keeps a rejected experiment selected and shows the error', async () => {
    setup(['first'], { fail: true })
    fireEvent.click(await screen.findByRole('button', { name: 'Delete experiment' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete experiment' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('worker is still running')
    expect(screen.getByRole('heading', { name: 'first' })).toBeVisible()
  })

  it('also removes a missing-artifact build history entry', async () => {
    const fetcher = setup([], { history: true })
    fireEvent.click(await screen.findByRole('button', { name: /Build history/ }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete experiment' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete “Old build”?' })
    expect(dialog).not.toHaveTextContent('Files are retained')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete experiment' }))
    expect(await screen.findByRole('heading', { name: 'No built games yet' })).toBeVisible()
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'DELETE')[0][0]).toBe('/api/build-history/old-benchmark')
  })
})

it('keeps full-list facets and counts while filtering attempts and recovery history', async () => {
  setup(['Alpha', 'beta'], { history: true })
  expect(await screen.findByRole('heading', { name: 'Alpha' })).toBeVisible()
  fireEvent.change(screen.getByRole('textbox', { name: 'Search built games' }), { target: { value: ' BETA ' } })
  expect(await screen.findByRole('heading', { name: 'beta' })).toBeVisible()
  expect(screen.getByText('2 playable · 1 need recovery · 2 attempts')).toBeVisible()
  expect(Array.from((screen.getByLabelText('Task') as HTMLSelectElement).options, option => option.value)).toEqual(['all', 'game'])
  expect(Array.from((screen.getByLabelText('Agent', { selector: 'select' }) as HTMLSelectElement).options, option => option.value)).toEqual(['all', 'fixture'])
  expect(Array.from((screen.getByLabelText('Status') as HTMLSelectElement).options, option => option.textContent)).toEqual(['All states', 'Agent Complete'])
  fireEvent.change(screen.getByLabelText('Agent', { selector: 'select' }), { target: { value: 'fixture' } })
  fireEvent.change(screen.getByLabelText('Task'), { target: { value: 'game' } })
  expect(screen.getByRole('heading', { name: 'beta' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: /Build history/ }))
  expect(screen.getByText('No recoverable build history matches this search.')).toBeVisible()
  fireEvent.change(screen.getByRole('textbox', { name: 'Search built games' }), { target: { value: ' OLD ' } })
  expect(await screen.findByRole('heading', { name: 'Old build' })).toBeVisible()
})
