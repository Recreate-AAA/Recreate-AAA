import { useState } from 'react'
import type { WikiResearchConfig, WikiResearchStatus } from '../types'

export const defaultWikiResearchConfig = (): WikiResearchConfig => ({
  enabled: false, game_name: '', game_version: '', seed_urls: [], max_pages: 40,
})

export function wikiResearchError(value: WikiResearchConfig): string | null {
  if (!value.enabled) return null
  if (!Number.isInteger(value.max_pages) || value.max_pages < 1 || value.max_pages > 100) return 'Choose a Wiki page limit from 1 to 100.'
  if (value.seed_urls.some(url => {
    try { return !['http:', 'https:'].includes(new URL(url).protocol) } catch { return true }
  })) return 'Enter one complete http:// or https:// Wiki URL per line.'
  return null
}

export function WikiResearchOptions({ value, onChange, disabled = false }: {
  value: WikiResearchConfig
  onChange: (value: WikiResearchConfig) => void
  disabled?: boolean
}) {
  const [urls, setUrls] = useState(value.seed_urls.join('\n'))
  const [pageLimit, setPageLimit] = useState(String(value.max_pages))
  const error = wikiResearchError(value)
  return <fieldset className="wiki-research-options" disabled={disabled}>
    <legend>Rubric sources</legend>
    <label className="wiki-research-toggle"><input type="checkbox" checked={value.enabled} onChange={event => onChange({ ...value, enabled: event.target.checked })} />Use official / community Wiki</label>
    <p>Add mechanics and values from full Wiki articles to evaluation rubrics. Article snapshots and read coverage are saved.</p>
    {value.enabled && <div className="wiki-research-fields">
      <label><span>Game name (optional)</span><input value={value.game_name} onChange={event => onChange({ ...value, game_name: event.target.value })} placeholder="Sekiro: Shadows Die Twice" /><small>Leave blank to identify the game from the video.</small></label>
      <label><span>Game version / platform (optional)</span><input value={value.game_version} onChange={event => onChange({ ...value, game_version: event.target.value })} placeholder="1.06 · PC" /></label>
      <label className="wiki-research-urls"><span>Wiki URLs (optional)</span><textarea rows={3} value={urls} onChange={event => {
        setUrls(event.target.value)
        onChange({ ...value, seed_urls: event.target.value.split(/\r?\n/).map(url => url.trim()).filter(Boolean) })
      }} placeholder="https://example.wiki/Game" /><small>One per line; leave blank to discover sources.</small></label>
      <label><span>Wiki page limit</span><input type="number" min={1} max={100} step={1} value={pageLimit} onChange={event => {
        setPageLimit(event.target.value)
        onChange({ ...value, max_pages: Number(event.target.value) })
      }} /><small>1–100 articles; default 40.</small></label>
    </div>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </fieldset>
}

export function WikiResearchSummary({ config, status }: { config: WikiResearchConfig; status?: WikiResearchStatus | null }) {
  return <section className="wiki-research-summary" aria-label="Retained Wiki research">
    <strong>Wiki research</strong>
    <p>{config.game_name || 'Game: from video'}{config.game_version ? ` · ${config.game_version}` : ''} · Up to {config.max_pages} pages.</p>
    <p>Settings are fixed for this analysis; use a new video project to change them.</p>
    {status ? <WikiSourceCoverage status={status} /> : <p>Waiting for Wiki sources.</p>}
    {config.seed_urls.length > 0 && <details><summary>Requested Wiki URLs</summary><ul>{config.seed_urls.map(url => <li key={url}>{url}</li>)}</ul></details>}
  </section>
}

function WikiSourceCoverage({ status }: { status: WikiResearchStatus }) {
  if (status.status === 'error') return <p className="inline-error" role="alert">{status.error || 'Unable to read the saved Wiki research status.'}</p>
  const incomplete = Math.max(0, status.sourceCount - status.readCompleteCount)
  return <>
    <p className="wiki-research-counts">{status.readCompleteCount} of {status.sourceCount} sources fully read · {incomplete} incomplete · {status.failures.length} failed request{status.failures.length === 1 ? '' : 's'}</p>
    {status.limitReached && <p>Page limit reached; coverage is partial.</p>}
    {(status.sources.length > 0 || status.failures.length > 0) && <details><summary>Source coverage</summary><ul>
      {status.sources.map(source => <li key={source.id}>
        {source.artifactUrl ? <a href={source.artifactUrl} target="_blank" rel="noreferrer">{source.title || source.url} · snapshot</a> : <span>{source.title || source.url}</span>}
        <small>{source.read_complete ? 'Fully read' : 'Read incomplete'}{source.kind ? ` · ${source.kind}` : ''}</small>
        <span className="wiki-source-url">{source.final_url || source.url}</span>
      </li>)}
      {status.failures.map((failure, index) => <li key={`${failure.url}-${index}`}><span>{failure.url}</span><small>Request failed: {failure.error}</small></li>)}
    </ul>{status.failures.length > 0 && <p>Past failures are kept here even if a later retry succeeded.</p>}</details>}
    {status.manifestUrl && <a href={status.manifestUrl} target="_blank" rel="noreferrer">Source manifest</a>}
  </>
}
