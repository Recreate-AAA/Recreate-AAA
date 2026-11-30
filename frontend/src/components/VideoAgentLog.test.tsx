import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { VideoAgentLog, videoAgentActivity } from './VideoAgentLog'

afterEach(cleanup)

it('shows the latest tool status and public output without reasoning or binary payloads', () => {
  const output = videoAgentActivity([
    { type: 'item.started', item: { id: 'tool-1', type: 'mcp_tool_call', server: 'video', tool: 'detect_objects', status: 'in_progress' } },
    { type: 'item.completed', item: { id: 'tool-1', type: 'mcp_tool_call', server: 'video', tool: 'detect_objects', status: 'completed', arguments: { checkpoint_ids: ['cp-1'] }, result: { content: [{ type: 'text', text: '13 proposals' }, { type: 'image', data: 'binary-image-data' }] } } },
    { type: 'item.completed', item: { id: 'cmd-1', type: 'command_execution', command: 'inspect frames', aggregated_output: '16 frames', exit_code: 0 } },
    { type: 'item.completed', item: { id: 'reason-1', type: 'reasoning', text: 'private reasoning' } },
    { type: 'item.completed', item: { id: 'msg-1', type: 'agent_message', text: 'Reviewing the next checkpoint.' } },
  ])
  expect(output.match(/detect_objects/g)).toHaveLength(1)
  expect(output).toContain('[completed] video.detect_objects')
  expect(output).toContain('13 proposals')
  expect(output).toContain('16 frames\nExit code: 0')
  expect(output).toContain('Reviewing the next checkpoint.')
  expect(output).not.toMatch(/binary-image-data|private reasoning/)
})

it('keeps both streams visible, follows updates, and retains output when the job stops', () => {
  const onRefresh = vi.fn()
  const props = { events: [], terminal: '', running: true, pending: false, onRefresh }
  const view = render(<VideoAgentLog {...props} />)
  expect(screen.getByRole('region', { name: 'Video Agent terminal log' })).toBeVisible()
  expect(screen.getByText('Waiting for Agent activity…')).toBeVisible()
  fireEvent.click(screen.getByRole('tab', { name: 'Terminal output' }))
  expect(screen.getByText(/Waiting for terminal output/)).toBeVisible()
  const log = screen.getByRole('log', { name: 'Video Agent terminal output' })
  Object.defineProperties(log, { scrollHeight: { configurable: true, value: 1000 }, clientHeight: { configurable: true, value: 200 } })
  view.rerender(<VideoAgentLog {...props} terminal="First warning" />)
  expect(log).toHaveTextContent('First warning')
  expect(log.scrollTop).toBe(1000)
  log.scrollTop = 100
  fireEvent.scroll(log)
  expect(screen.getByRole('checkbox', { name: 'Follow latest output' })).not.toBeChecked()
  view.rerender(<VideoAgentLog {...props} terminal={'First warning\nNext output'} />)
  expect(log.scrollTop).toBe(100)
  fireEvent.click(screen.getByRole('checkbox', { name: 'Follow latest output' }))
  expect(log.scrollTop).toBe(1000)
  fireEvent.click(screen.getByRole('button', { name: 'Refresh Video Agent log' }))
  expect(onRefresh).toHaveBeenCalledOnce()
  view.rerender(<VideoAgentLog {...props} running={false} terminal="Finished" />)
  expect(screen.getByText('Saved output')).toBeVisible()
  expect(log).toHaveTextContent('Finished')
})

it('formats activity only when its tab is visible and shows the complete newest output when reopened', () => {
  const readItem = vi.fn(() => ({ id: 'message', type: 'agent_message', text: 'Original activity' }))
  const event = { type: 'item.completed', get item() { return readItem() } }
  const props = { events: [event], terminal: 'Terminal output', running: true, pending: false, onRefresh: vi.fn() }
  const view = render(<VideoAgentLog {...props} />)
  expect(screen.getByRole('log')).toHaveTextContent('Original activity')
  fireEvent.click(screen.getByRole('tab', { name: 'Terminal output' }))
  readItem.mockClear()
  const latestOutput = 'Full new activity.\n'.repeat(100)
  readItem.mockReturnValue({ id: 'message', type: 'agent_message', text: latestOutput })
  for (let revision = 0; revision < 24; revision++) view.rerender(<VideoAgentLog {...props} events={[event]} terminal={`Terminal ${revision}`} />)
  expect(readItem).not.toHaveBeenCalled()
  expect(screen.getByRole('log')).toHaveTextContent('Terminal 23')
  fireEvent.click(screen.getByRole('tab', { name: 'Agent activity' }))
  expect(screen.getByRole('log').textContent).toBe(`[Agent]\n${latestOutput.trimEnd()}`)
  expect(readItem).toHaveBeenCalledOnce()
})
