import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { DevelopmentInputEditor } from './DevelopmentInputEditor'

afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.localStorage.clear() })

/** A fake server holding drafts; POST copies the task defaults into a new draft. */
function draftServer(drafts: Record<string, string>) {
  let created = 0
  const posts: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const draft = (id: string) => new Response(JSON.stringify({draftId:id, instruction:drafts[id], recordingIds:[], files:[], recordings:[]}))
    if (init?.method === 'POST') { const id = `copy-${++created}`; drafts[id] = 'Task defaults'; posts.push(id); return draft(id) }
    const id = decodeURIComponent(String(url).split('/development-inputs/')[1] ?? '')
    if (init?.method === 'PUT') { drafts[id] = JSON.parse(String(init.body)).instruction; return draft(id) }
    return id in drafts ? draft(id) : new Response(JSON.stringify({detail:'Development draft was not found'}), {status:404})
  }))
  return posts
}

const renderRemembered = () => render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
  <DevelopmentInputEditor taskId="game" rememberAs="build.game"/></QueryClientProvider>)

it('reopens the remembered draft after a reload, unsaved instruction edits included', async () => {
  const posts = draftServer({})
  renderRemembered()
  fireEvent.click(await screen.findByRole('button', {name:'Edit'}))
  fireEvent.change(screen.getByLabelText('Development instruction'), {target:{value:'Saved brief'}})
  fireEvent.click(screen.getByRole('button', {name:'Save selection'}))
  await screen.findByText('Instruction and recordings saved')
  fireEvent.change(screen.getByLabelText('Development instruction'), {target:{value:'Saved brief, then more'}})
  cleanup()
  renderRemembered()  // the page reloads
  expect(await screen.findByText('Saved brief, then more')).toBeInTheDocument()  // shown in the preview
  expect(screen.getByText('Unsaved changes to the instruction or recordings')).toBeInTheDocument()
  expect(posts).toEqual(['copy-1'])  // the same draft, not a new copy of the defaults
})

it('starts over from the task defaults, also when the remembered draft is gone', async () => {
  window.localStorage.setItem('build.game', 'deleted-draft')
  const posts = draftServer({})
  renderRemembered()
  expect(await screen.findByText('Task defaults')).toBeInTheDocument()
  expect(window.localStorage.getItem('build.game')).toBe('copy-1')
  fireEvent.click(screen.getByRole('button', {name:'Start from task defaults'}))
  await waitFor(() => expect(window.localStorage.getItem('build.game')).toBe('copy-2'))
  expect(posts).toEqual(['copy-1', 'copy-2'])
})

it('saves an explicit video selection then replaces it with extracted screenshots', async () => {
  let data = {draftId:'draft', instruction:'Short brief', recordingIds:[] as string[], files:[], recordings:[{sessionId:'take',label:'Level one',videoUrl:'/video'}]}
  const requests: Array<{url: string; body: unknown}> = []
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (init?.method) {
      const body = JSON.parse(init.body)
      requests.push({url:String(url),body})
      if (init.method === 'PUT') data = {...data,instruction:body.instruction,recordingIds:body.recording_ids}
      if (String(url).endsWith('/screenshots')) data = {...data,recordingIds:[]}
    }
    return new Response(JSON.stringify(data))
  }))
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><DevelopmentInputEditor taskId="game" draftId="draft"/></QueryClientProvider>)
  fireEvent.click(await screen.findByLabelText('Level one'))
  expect(screen.getByText('Short brief')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', {name:'Edit'}))
  fireEvent.change(screen.getByLabelText('Development instruction'), {target:{value:'Detailed instructions'}})
  fireEvent.click(screen.getByRole('button',{name:'Save selection'}))
  await waitFor(() => expect(requests[0].body).toEqual({instruction:'Detailed instructions',recording_ids:['take'],recording_mode:'video'}))
  const extract = screen.getByRole('button', {name:'Extract screenshots · take', hidden:true})
  await waitFor(() => expect(extract).toBeEnabled())
  fireEvent.click(extract)
  await waitFor(() => expect(requests[1].body).toEqual({recording_id:'take',count:12}))
  await waitFor(() => expect(screen.getByLabelText('Level one')).not.toBeChecked())
})

it('plays a recording from the selection list', async () => {
  const data = {draftId:'draft', instruction:'Short brief', recordingIds:[] as string[], files:[],
    recordings:[{sessionId:'take',label:'Level one',videoUrl:'/video/take'}, {sessionId:'boss',label:'Boss fight',videoUrl:'/video/boss'}]}
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(data))))
  const { container } = render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><DevelopmentInputEditor taskId="game" draftId="draft"/></QueryClientProvider>)
  fireEvent.click(await screen.findByRole('button', {name:'Preview Level one', hidden:true}))
  expect(container.querySelector('.recording-preview video')).toHaveAttribute('src', '/video/take')
  fireEvent.click(screen.getByRole('button', {name:'Preview Boss fight', hidden:true}))
  expect(container.querySelector('.recording-preview video')).toHaveAttribute('src', '/video/boss')
  expect(screen.getByLabelText('Level one')).not.toBeChecked()  // previewing does not select
  fireEvent.click(screen.getByRole('button', {name:'Preview Boss fight', hidden:true}))
  expect(container.querySelector('.recording-preview')).toBeNull()
})

it('previews the instruction and lists only the other agent files', async () => {
  const data = {draftId:'draft', instruction:'# Brief\n\nSee [the wiki](wiki/README.md).', recordingIds:[] as string[], recordingMode:'session',
    files:[{path:'instruction.md',bytes:40},{path:'wiki/README.md',bytes:12}], recordings:[]}
  vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(String(url).includes('/file?') ? '# Wiki index' : JSON.stringify(data))))
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><DevelopmentInputEditor taskId="game" draftId="draft"/></QueryClientProvider>)
  expect(await screen.findByRole('heading', {name:'Brief'})).toBeInTheDocument()
  expect(screen.queryByLabelText('Development instruction')).not.toBeInTheDocument()
  expect(screen.getByText('1 file besides the instruction')).toBeInTheDocument()
  expect(screen.queryByRole('button', {name:/^instruction\.md/})).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('link', {name:'the wiki'}))
  expect(await screen.findByRole('heading', {name:'Wiki index'})).toBeInTheDocument()
  expect(screen.getByText('Files given to the agent').closest('details')).toHaveAttribute('open')
})
