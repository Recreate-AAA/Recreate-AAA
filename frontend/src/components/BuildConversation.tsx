import { useEffect, useMemo, useRef, useState } from 'react'
import { MessageSquare, RotateCcw } from 'lucide-react'

type Entry = { id: string; role: 'assistant' | 'user' | 'tool' | 'error'; text: string; title?: string; status?: string }
const object = (value: unknown): Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
const string = (value: unknown) => typeof value === 'string' ? value : ''
const bounded = (value: string) => value.length > 16000 ? `${value.slice(0, 16000)}\n[Output truncated]` : value

function contentText(value: unknown): string {
  if (Array.isArray(value)) return value.map(contentText).filter(Boolean).join('\n')
  const part = object(value)
  if (part.type === 'text') return string(part.text)
  if (part.type === 'content') return contentText(part.content)
  if (part.type === 'diff') return `Changed ${string(part.path)}`
  return ''
}

/** Project public messages and tool updates from the existing native event log. */
export function buildConversation(log: string): Entry[] {
  const entries: Entry[] = []
  const tools = new Map<string, Entry>()
  const messages = new Map<string, Entry>()
  let current: Entry | undefined
  for (const [index, line] of log.split('\n').entries()) {
    let event: Record<string, unknown>
    try { event = object(JSON.parse(line)) } catch { continue } // A bounded tail can start mid-event.
    if (event.type === 'conversation.entry') {
      const entry = object(event.entry)
      if (['assistant', 'user', 'tool', 'error'].includes(string(entry.role))) entries.push({ id: string(entry.id), role: entry.role as Entry['role'], text: string(entry.text), title: string(entry.title), status: string(entry.status) })
      continue
    }
    const params = object(event.params)
    const update = object(params.update ?? event.update)
    const kind = string(update.sessionUpdate ?? update.session_update)
    if (kind === 'agent_message_chunk' || kind === 'user_message_chunk') {
      const text = contentText(update.content)
      if (!text) continue
      const role = kind === 'agent_message_chunk' ? 'assistant' : 'user'
      if (!current || current.role !== role) {
        current = { id: `message-${index}`, role, text: '' }
        entries.push(current)
      }
      current.text += text
    } else if (kind === 'tool_call' || kind === 'tool_call_update') {
      current = undefined
      const id = string(update.toolCallId ?? update.tool_call_id) || `tool-${index}`
      let entry = tools.get(id)
      const raw = object(update.rawOutput)
      const output = string(raw.formatted_output) || contentText(raw.content) || contentText(update.content)
      const delta = string(object(object(update._meta).terminal_output_delta).data)
      // Token/usage metadata updates carry no conversation content.
      if (!entry && !update.title && !output && !delta) continue
      if (!entry) {
        entry = { id, role: 'tool', text: '', title: 'Tool call' }
        tools.set(id, entry); entries.push(entry)
      }
      if (update.title) entry.title = string(update.title)
      if (update.status) entry.status = string(update.status)
      if (output) entry.text = bounded(output)
      else if (delta) entry.text = bounded(entry.text + delta)
    } else if (event.type === 'item.started' || event.type === 'item.completed' || event.type === 'item.updated') {
      current = undefined
      const item = object(event.item)
      const id = string(item.id) || `item-${index}`
      if (item.type === 'agent_message') {
        const entry = messages.get(id) ?? { id, role: 'assistant' as const, text: '' }
        if (!messages.has(id)) { messages.set(id, entry); entries.push(entry) }
        entry.text = string(item.text)
      } else if (['command_execution', 'mcp_tool_call', 'file_change'].includes(string(item.type))) {
        const entry = tools.get(id) ?? { id, role: 'tool' as const, text: '' }
        if (!tools.has(id)) { tools.set(id, entry); entries.push(entry) }
        entry.title = string(item.command ?? item.tool) || 'File changes'
        entry.status = string(item.status) || (event.type === 'item.started' ? 'running' : 'completed')
        entry.text = bounded(string(item.aggregated_output) || contentText(object(item.result).content) || (Array.isArray(item.changes) ? item.changes.map(value => string(object(value).path)).join('\n') : ''))
      }
    } else if (event.type === 'error' || event.error) {
      current = undefined
      entries.push({ id: `error-${index}`, role: 'error', text: string(object(event.error).message ?? event.message) || 'Harness reported an error.' })
    } else if (event.type === 'turn.completed' || event.result) {
      current = undefined
    }
  }
  return entries
}

export function BuildConversation({ log, running, pending, error, onRefresh }: { log: string; running: boolean; pending: boolean; error?: Error | null; onRefresh: () => void }) {
  const entries = useMemo(() => buildConversation(log), [log])
  const [follow, setFollow] = useState(true)
  const feed = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (follow && feed.current) feed.current.scrollTop = feed.current.scrollHeight
  }, [entries, follow])
  return <section className="build-conversation" aria-label="Build conversation">
    <header><div><MessageSquare size={17} /><strong>Build conversation</strong><span>{running ? 'Live' : 'Saved conversation'}</span></div><button className="button ghost compact" onClick={onRefresh} disabled={pending} aria-label="Refresh Build conversation"><RotateCcw size={14} />Refresh</button></header>
    <div className="conversation-controls"><span>Agent messages and tool calls</span><label><input type="checkbox" checked={follow} onChange={event => setFollow(event.target.checked)} />Follow latest</label></div>
    {error && <p className="inline-error" role="alert">{error.message}</p>}
    <div className="conversation-feed" role="log" aria-label="Build messages" aria-live="off" ref={feed} tabIndex={0} onScroll={event => {
      const node = event.currentTarget
      setFollow(node.scrollHeight - node.scrollTop - node.clientHeight < 32)
    }}>
      {log.startsWith('[Earlier Harness output omitted]') && <p className="conversation-notice">Showing recent conversation. Earlier output remains in the saved run logs.</p>}
      {entries.map(entry => entry.role === 'tool' ? <details className="conversation-tool" key={entry.id}><summary><span>{entry.title}</span><small>{entry.status?.replaceAll('_', ' ')}</small></summary><pre>{entry.text || 'No text output for this tool call.'}</pre></details> : <article className={`conversation-message ${entry.role}`} key={entry.id}><strong>{entry.role === 'assistant' ? 'Builder' : entry.role === 'user' ? 'You' : 'Error'}</strong><p>{entry.text}</p></article>)}
      {!entries.length && <p className="conversation-notice">{pending ? 'Loading conversation…' : running ? 'Waiting for the Builder’s next message or tool call…' : 'No conversation messages retained yet.'}</p>}
    </div>
  </section>
}
