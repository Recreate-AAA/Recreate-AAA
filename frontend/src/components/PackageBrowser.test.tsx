import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { resolveRelative } from '../markdown'
import { PackageBrowser, representativeFile } from './PackageBrowser'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const files = [
  { path: 'instruction.md', bytes: 120 },
  { path: 'wiki/README.md', bytes: 90 },
  { path: 'wiki/ryu.md', bytes: 300 },
  { path: 'wiki/images/ryu/5lp.png', bytes: 2048 },
  { path: 'wiki/data/ryu.json', bytes: 40 },
]
const contents: Record<string, string> = {
  'instruction.md': '# Brief\n\nRead [the wiki](wiki/README.md).',
  'wiki/README.md': '| File | Content |\n| --- | --- |\n| [ryu.md](ryu.md) | Ryu |\n\n<img src="images/ryu/5lp.png" alt="5LP" height="200">',
  'wiki/ryu.md': '## Standing Light Punch\n\nFour frames.',
  'wiki/data/ryu.json': '{"moveId":"ryu_5lp","startup":"4"}',
}
const fileUrl = (path: string) => `/files?path=${encodeURIComponent(path)}`

function renderBrowser() {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = decodeURIComponent(String(url).split('path=')[1])
    return path in contents ? new Response(contents[path]) : new Response('missing', { status: 404 })
  }))
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <PackageBrowser files={files} fileUrl={fileUrl} />
  </QueryClientProvider>)
}

it('opens the shallowest instruction and follows Markdown links inside the package', async () => {
  renderBrowser()
  expect(await screen.findByRole('heading', { name: 'Brief' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('link', { name: 'the wiki' }))
  const image = await screen.findByAltText('5LP')
  expect(image).toHaveAttribute('src', fileUrl('wiki/images/ryu/5lp.png'))
  expect(image.style.maxHeight).toBe('200px')
  expect(screen.getByRole('table').parentElement).toHaveClass('markdown-table')
  fireEvent.click(screen.getByRole('link', { name: 'ryu.md' }))
  expect(await screen.findByRole('heading', { name: 'Standing Light Punch' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /ryu\.md/ })).toHaveAttribute('aria-current', 'true')
})

it('opens a linked folder at its representative file', async () => {
  contents['wiki/README.md'] += '\n\nSee [the sprites](images/ryu/).'
  renderBrowser()
  fireEvent.click(await screen.findByRole('link', { name: 'the wiki' }))
  fireEvent.click(await screen.findByRole('link', { name: 'the sprites' }))
  expect(await screen.findByAltText('wiki/images/ryu/5lp.png')).toHaveAttribute('src', fileUrl('wiki/images/ryu/5lp.png'))
})

it('pretty-prints JSON, previews images and filters by path', async () => {
  renderBrowser()
  fireEvent.click(await screen.findByRole('button', { name: /data/ }))
  fireEvent.click(screen.getByRole('button', { name: /ryu\.json/ }))
  await waitFor(() => expect(document.querySelector('.code-view')?.textContent).toBe('{\n  "moveId": "ryu_5lp",\n  "startup": "4"\n}'))
  fireEvent.change(screen.getByLabelText('Filter files'), { target: { value: '5lp' } })
  const match = screen.getByRole('button', { name: /5lp\.png/ })
  expect(match).toHaveTextContent('5lp.png wiki/images/ryu')
  fireEvent.click(match)
  expect(screen.getByAltText('wiki/images/ryu/5lp.png')).toHaveAttribute('src', fileUrl('wiki/images/ryu/5lp.png'))
})

it('resolves only package-relative references', () => {
  expect(resolveRelative('wiki', 'images/a b.png')).toBe('wiki/images/a b.png')
  expect(resolveRelative('wiki', '../instruction.md#goal')).toBe('instruction.md')
  expect(resolveRelative('wiki', '../../escape.md')).toBeNull()
  expect(resolveRelative('wiki', 'https://example.com/x.png')).toBeNull()
  expect(resolveRelative('wiki', '#anchor')).toBeNull()
  expect(representativeFile(files, 'wiki')?.path).toBe('wiki/README.md')
})
