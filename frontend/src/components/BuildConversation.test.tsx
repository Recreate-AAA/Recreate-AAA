import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { BuildConversation, buildConversation } from './BuildConversation'

afterEach(cleanup)
const acp = (update: Record<string, unknown>) => JSON.stringify({ method: 'session/update', params: { update } })

it('joins native ACP message chunks and updates tools while omitting private and binary content', () => {
  const entries = buildConversation([
    '[Earlier Harness output omitted]', 'broken beginning of an event',
    acp({ sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: 'Checking ' } }),
    acp({ sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: 'the Peashooter.' } }),
    acp({ sessionUpdate: 'agent_thought_chunk', content: { type: 'text', text: 'private reasoning' } }),
    acp({ sessionUpdate: 'tool_call', toolCallId: 'check', title: 'Inspect sprite', status: 'in_progress' }),
    acp({ sessionUpdate: 'tool_call_update', toolCallId: 'check', status: 'completed', content: [{ type: 'content', content: { type: 'text', text: 'Sprite checked.' } }, { type: 'content', content: { type: 'image', data: 'binary-payload' } }] }),
    acp({ sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: 'Continuing in the same session.' } }),
  ].join('\n'))
  expect(entries).toHaveLength(3)
  expect(entries[0].text).toBe('Checking the Peashooter.')
  expect(entries[1]).toMatchObject({ role: 'tool', title: 'Inspect sprite', status: 'completed', text: 'Sprite checked.' })
  expect(JSON.stringify(entries)).not.toMatch(/private reasoning|binary-payload/)
})

it('supports Codex CLI events without repeating completed tools or messages', () => {
  const log = [
    { type: 'item.started', item: { id: 'cmd', type: 'command_execution', command: 'npm test' } },
    { type: 'item.completed', item: { id: 'cmd', type: 'command_execution', command: 'npm test', aggregated_output: 'Passed' } },
    { type: 'item.completed', item: { id: 'private', type: 'reasoning', text: 'hidden' } },
    { type: 'item.updated', item: { id: 'message', type: 'agent_message', text: 'Build' } },
    { type: 'item.completed', item: { id: 'message', type: 'agent_message', text: 'Build ready.' } },
  ].map(event => JSON.stringify(event)).join('\n')
  expect(buildConversation(log)).toMatchObject([{ role: 'tool', text: 'Passed' }, { role: 'assistant', text: 'Build ready.' }])
})

it('keeps the saved conversation visible after the Build stops', () => {
  const log = acp({ sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: 'Inspecting the final board.' } })
  const props = { log, running: true, pending: false, onRefresh: vi.fn() }
  const view = render(<BuildConversation {...props} />)
  expect(screen.getByRole('region', { name: 'Build conversation' })).toBeVisible()
  expect(screen.getByRole('log', { name: 'Build messages' })).toHaveTextContent('Inspecting the final board.')
  view.rerender(<BuildConversation {...props} running={false} />)
  expect(screen.getByText('Saved conversation')).toBeVisible()
  expect(screen.getByText('Inspecting the final board.')).toBeVisible()
})

it('reads native terminal deltas and final output without empty status-only tools', () => {
  const start = acp({ sessionUpdate: 'tool_call', toolCallId: 'exec', title: 'npm test', status: 'in_progress', content: [{ type: 'terminal', terminalId: 'exec' }] })
  const delta = acp({ sessionUpdate: 'tool_call_update', toolCallId: 'exec', _meta: { terminal_output_delta: { data: 'Passed' } } })
  expect(buildConversation(`${start}\n${delta}`)[0].text).toBe('Passed')
  const done = acp({ sessionUpdate: 'tool_call_update', toolCallId: 'exec', status: 'completed', rawOutput: { formatted_output: 'Passed\n', exit_code: 0 } })
  const orphan = acp({ sessionUpdate: 'tool_call_update', toolCallId: 'orphan', status: 'completed' })
  expect(buildConversation([start, delta, done, orphan].join('\n'))).toEqual([{ id: 'exec', role: 'tool', title: 'npm test', text: 'Passed\n', status: 'completed' }])
})

it('renders merged server entries with stable tool names and saved output', () => {
  const log = [
    '[Earlier Harness output omitted]',
    JSON.stringify({ type: 'conversation.entry', entry: { id: 'exec', role: 'tool', title: 'node verify.mjs', text: '160 checks passed', status: 'completed' } }),
    JSON.stringify({ type: 'conversation.entry', entry: { id: 'message-1024', role: 'assistant', text: 'Build ready.' } }),
  ].join('\n')
  render(<BuildConversation log={log} running={false} pending={false} onRefresh={vi.fn()} />)
  expect(screen.getByText('node verify.mjs')).toBeVisible()
  expect(screen.getByText('160 checks passed')).toBeInTheDocument()
  expect(screen.getByText('Build ready.')).toBeVisible()
  expect(screen.queryByText('No text output for this tool call.')).not.toBeInTheDocument()
})
