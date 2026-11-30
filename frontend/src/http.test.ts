import { afterEach, expect, it, vi } from 'vitest'
import { api } from './api'


afterEach(() => vi.unstubAllGlobals())

it('preserves JSON mutations, binary upload headers, and artifact text', async () => {
  const fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ saved: true })))
  vi.stubGlobal('fetch', fetcher)
  await expect(api.createRecordingTask({ task_id: 't', name: 'Game', instruction: 'Recreate' })).resolves.toEqual({ saved: true })
  expect(fetcher).toHaveBeenLastCalledWith('/api/recording-tasks', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_id: 't', name: 'Game', instruction: 'Recreate' }),
  })
  const blob = new Blob(['pixels'])
  await api.writeDevelopmentFile('task', 'draft', 'image.png', blob)
  expect(fetcher).toHaveBeenLastCalledWith('/api/tasks/task/development-inputs/draft/file?path=image.png', {
    method: 'PUT', body: blob, headers: { 'Content-Type': 'application/octet-stream' },
  })
  fetcher.mockResolvedValueOnce(new Response('Complete\nartifact\n'))
  await expect(api.artifactText('/artifact')).resolves.toBe('Complete\nartifact\n')
  fetcher.mockResolvedValueOnce(new Response('', { status: 404 }))
  await expect(api.artifactText('/missing')).rejects.toThrow('Artifact failed to load (404)')
})

