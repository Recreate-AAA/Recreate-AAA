import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { RotateCcw, Terminal } from 'lucide-react'
import { Tabs } from './Tabs'

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : value == null ? '' : JSON.stringify(value, null, 2)
}

/** Only render public output/tool events; skip reasoning and binary image payloads. */
export function videoAgentActivity(events: Array<Record<string, unknown>>): string {
  const entries = new Map<string, string>()
  events.forEach((event, index) => {
    const item = record(event.item)
    const status = String(item.status ?? (event.type === 'item.started' ? 'running' : 'completed'))
    const key = String(item.id ?? `event-${index}`)
    let output = ''
    if (item.type === 'command_execution') {
      output = `[${status}] $ ${text(item.command)}\n${text(item.aggregated_output)}${item.exit_code == null ? '' : `\nExit code: ${item.exit_code}`}`
    } else if (item.type === 'mcp_tool_call') {
      const result = record(item.result)
      const content = Array.isArray(result.content) ? result.content.map(record).filter(part => part.type === 'text').map(part => text(part.text)).join('\n') : ''
      output = `[${status}] ${item.server ? `${item.server}.` : ''}${text(item.tool)}\n${text(item.arguments)}${content ? `\n${content}` : ''}${item.error ? `\nError: ${text(item.error)}` : ''}`
    } else if (item.type === 'file_change') {
      const changes = Array.isArray(item.changes) ? item.changes.map(record).map(change => `${text(change.kind)} ${text(change.path)}`).join('\n') : ''
      output = `[${status}] File changes\n${changes}`
    } else if (item.type === 'agent_message') {
      output = `[Agent]\n${text(item.text)}`
    } else if (item.type === 'error' || event.type === 'error') {
      output = `[Error] ${text(item.message ?? event.message)}`
    } else if (event.type === 'thread.started') {
      output = `[Session] ${text(event.thread_id)}`
    } else if (event.type === 'turn.started' || event.type === 'turn.completed') {
      output = event.type === 'turn.started' ? '[Turn started]' : '[Turn completed]'
    } else if (event.type === 'goal.terminal' || event.type === 'video_agent.inventory_pending') {
      output = `[${event.type}] ${text(event.message ?? event.goal_status ?? event.pending)}`
    }
    if (output) entries.set(key, output.length > 8000 ? `${output.slice(0, 8000)}\n[Output truncated]` : output.trimEnd())
  })
  return [...entries.values()].join('\n\n')
}

export function VideoAgentLog({ events, terminal, running, pending, onRefresh }: {
  events: Array<Record<string, unknown>>; terminal: string; running: boolean; pending: boolean; onRefresh: () => void
}) {
  const [tab, setTab] = useState<'activity' | 'terminal'>('activity')
  const [follow, setFollow] = useState(true)
  const output = useRef<HTMLPreElement>(null)
  const id = useId()
  const activity = useMemo(() => tab === 'activity' ? videoAgentActivity(events) : '', [events, tab])
  const contents = tab === 'activity' ? activity : terminal
  useEffect(() => {
    if (follow && output.current) output.current.scrollTop = output.current.scrollHeight
  }, [contents, follow, tab])
  return <section className="analysis-terminal" aria-label="Video Agent terminal log">
    <header><div><Terminal size={16} /><strong>Terminal log</strong><span className={running ? 'live' : ''}>{running ? 'Live · refreshes every second' : 'Saved output'}</span></div><button className="button ghost compact" disabled={pending} onClick={onRefresh} aria-label="Refresh Video Agent log"><RotateCcw size={14} />Refresh</button></header>
    <div className="analysis-log-controls"><Tabs label="Video Agent log streams" items={[{ id: 'activity', label: 'Agent activity' }, { id: 'terminal', label: 'Terminal output' }]} value={tab} onChange={setTab} className="analysis-log-tabs" panelId={id} /><label><input type="checkbox" checked={follow} onChange={event => setFollow(event.target.checked)} />Follow latest output</label></div>
    <div id={id} role="tabpanel" aria-label={tab === 'activity' ? 'Agent activity' : 'Terminal output'}>
      <pre ref={output} role="log" aria-live="off" aria-label={tab === 'activity' ? 'Video Agent activity output' : 'Video Agent terminal output'} tabIndex={0} onScroll={event => {
        const node = event.currentTarget
        setFollow(node.scrollHeight - node.scrollTop - node.clientHeight < 32)
      }}>{contents || (running ? tab === 'activity' ? 'Waiting for Agent activity…' : 'Waiting for terminal output. Tool calls and responses appear in Agent activity.' : 'No output retained for this stream.')}</pre>
    </div>
    <footer>{tab === 'activity' ? 'Recent tool calls, command output, file changes, and Agent messages.' : 'Process diagnostics and errors · latest 50,000 characters.'}</footer>
  </section>
}
