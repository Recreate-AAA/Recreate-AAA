import { useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, ExternalLink, File, FileCode2, FileJson, FileText, Film, Folder, FolderOpen, Image, Music, Search } from 'lucide-react'
import { headingKey, renderMarkdown } from '../markdown'
import type { PackageFile } from '../types'
import { formatBytes } from '../utils'

export type FolderNote = { label: string; detail?: string; audience?: 'agent' | 'hidden' }

type Kind = 'markdown' | 'json' | 'jsonl' | 'text' | 'image' | 'video' | 'audio' | 'other'
type FolderNode = { name: string; path: string; folders: FolderNode[]; files: PackageFile[]; count: number; bytes: number }

const TEXT_LIMIT = 3_000_000
const LINE_LIMIT = 500
const EXTENSIONS: Record<Kind, string[]> = {
  markdown: ['md', 'markdown'],
  json: ['json'],
  jsonl: ['jsonl', 'ndjson'],
  text: ['txt', 'csv', 'tsv', 'yaml', 'yml', 'toml', 'log', 'py', 'js', 'mjs', 'ts', 'tsx', 'css', 'html', 'xml', 'gd', 'tscn', 'tres', 'cfg', 'ini', 'sh', 'bat', 'ps1'],
  image: ['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'avif'],
  video: ['webm', 'mp4', 'mkv', 'mov', 'm4v'],
  audio: ['ogg', 'wav', 'mp3', 'm4a', 'opus', 'flac'],
  other: [],
}
const PRIORITY = ['readme.md', 'instruction.md', 'features.md', 'index.md']

export function kindOf(path: string): Kind {
  const extension = path.includes('.') ? path.slice(path.lastIndexOf('.') + 1).toLowerCase() : ''
  return (Object.keys(EXTENSIONS) as Kind[]).find(kind => EXTENSIONS[kind].includes(extension)) ?? 'other'
}

const fileRank = (file: PackageFile) => {
  const name = file.path.slice(file.path.lastIndexOf('/') + 1).toLowerCase()
  const index = PRIORITY.indexOf(name)
  return index < 0 ? PRIORITY.length : index
}

function buildTree(files: PackageFile[]): FolderNode {
  const root: FolderNode = { name: '', path: '', folders: [], files: [], count: 0, bytes: 0 }
  const index = new Map<string, FolderNode>([['', root]])
  for (const file of files) {
    const parts = file.path.split('/')
    let node = root
    root.count += 1
    root.bytes += file.bytes
    for (let depth = 0; depth < parts.length - 1; depth += 1) {
      const path = parts.slice(0, depth + 1).join('/')
      let child = index.get(path)
      if (!child) {
        child = { name: parts[depth], path, folders: [], files: [], count: 0, bytes: 0 }
        index.set(path, child)
        node.folders.push(child)
      }
      child.count += 1
      child.bytes += file.bytes
      node = child
    }
    node.files.push(file)
  }
  const sort = (node: FolderNode) => {
    node.folders.sort((a, b) => a.name.localeCompare(b.name))
    node.files.sort((a, b) => fileRank(a) - fileRank(b) || a.path.localeCompare(b.path))
    node.folders.forEach(sort)
  }
  sort(root)
  return root
}

/** The file to open when a folder is chosen: a README-like document, then any Markdown, then the first file. */
export function representativeFile(files: PackageFile[], folder: string): PackageFile | undefined {
  const prefix = folder ? `${folder}/` : ''
  const inside = files.filter(file => file.path === folder || file.path.startsWith(prefix))
  const depth = (file: PackageFile) => file.path.split('/').length
  return [...inside].sort((a, b) => depth(a) - depth(b) || fileRank(a) - fileRank(b)
    || Number(kindOf(b.path) === 'markdown') - Number(kindOf(a.path) === 'markdown') || a.path.localeCompare(b.path))[0]
}

/** Folders holding only one subfolder display as a single row, like an editor's compact tree. */
function compact(start: FolderNode): { folder: FolderNode; label: string } {
  let folder = start
  const names = [folder.name]
  while (!folder.files.length && folder.folders.length === 1) {
    folder = folder.folders[0]
    names.push(folder.name)
  }
  return { folder, label: names.join('/') }
}

function ancestors(path: string): string[] {
  const parts = path.split('/')
  return parts.slice(0, -1).map((_, index) => parts.slice(0, index + 1).join('/'))
}

function FileIcon({ path }: { path: string }) {
  const kind = kindOf(path)
  const Icon = { markdown: FileText, json: FileJson, jsonl: FileJson, text: FileCode2, image: Image, video: Film, audio: Music, other: File }[kind]
  return <Icon size={14} aria-hidden="true" />
}

export function PackageBrowser({ files, fileUrl, selected, onSelect, describe, actions, emptyText = 'No files yet.' }: {
  files: PackageFile[]
  fileUrl: (path: string, playback?: boolean) => string
  selected?: string
  onSelect?: (path: string) => void
  describe?: (folder: string) => FolderNote | undefined
  actions?: (file: PackageFile) => ReactNode
  emptyText?: string
}) {
  const tree = useMemo(() => buildTree(files), [files])
  const byPath = useMemo(() => new Map(files.map(file => [file.path, file])), [files])
  const [ownSelection, setOwnSelection] = useState<string>()
  // A folder path (e.g. from a Markdown link) selects that folder's representative file.
  const resolve = (path?: string) => path === undefined || byPath.has(path) ? path : representativeFile(files, path)?.path
  const current = resolve(selected ?? ownSelection)
  const choose = (path: string) => {
    const target = resolve(path)
    if (!target) return
    setOwnSelection(target)
    onSelect?.(target)
  }
  const [open, setOpen] = useState<Set<string>>(() => new Set(tree.folders.map(folder => compact(folder).folder.path)))
  const [filter, setFilter] = useState('')
  const file = current ? byPath.get(current) : undefined

  useEffect(() => {
    if (!current || !byPath.has(current)) {
      const fallback = representativeFile(files, '')
      if (fallback && fallback.path !== current) setOwnSelection(fallback.path)
    }
  }, [byPath, current, files])
  useEffect(() => {
    if (current) setOpen(previous => {
      const missing = ancestors(current).filter(path => !previous.has(path))
      return missing.length ? new Set([...previous, ...missing]) : previous
    })
  }, [current])

  if (!files.length) return <p className="package-empty">{emptyText}</p>
  const toggle = (path: string) => setOpen(previous => {
    const next = new Set(previous)
    if (next.has(path)) next.delete(path)
    else next.add(path)
    return next
  })
  const query = filter.trim().toLowerCase()
  const matches = query ? files.filter(item => item.path.toLowerCase().includes(query)).slice(0, 300) : []

  const fileRow = (item: PackageFile, depth: number, showDirectory = false) => {
    const slash = item.path.lastIndexOf('/')
    return <button key={item.path} type="button" className={`package-row file${item.path === current ? ' selected' : ''}`}
      style={{ paddingLeft: 10 + depth * 14 }} aria-current={item.path === current ? 'true' : undefined}
      title={item.path} onClick={() => choose(item.path)}>
      <FileIcon path={item.path} />
      <span className="package-name">{item.path.slice(slash + 1)}{showDirectory && slash >= 0 && <span className="package-directory"> {item.path.slice(0, slash)}</span>}</span>
      <span className="package-size">{formatBytes(item.bytes)}</span>
    </button>
  }

  const folderRows = (node: FolderNode, depth: number): ReactNode[] => node.folders.flatMap(start => {
    const { folder, label } = compact(start)
    const expanded = open.has(folder.path)
    const note = describe?.(folder.path)
    const row = <button key={folder.path} type="button" className="package-row folder" style={{ paddingLeft: 4 + depth * 14 }}
      aria-expanded={expanded} title={note ? `${note.label}${note.detail ? `: ${note.detail}` : ''}` : folder.path} onClick={() => toggle(folder.path)}>
      <ChevronRight size={13} className="package-chevron" aria-hidden="true" />
      {expanded ? <FolderOpen size={14} aria-hidden="true" /> : <Folder size={14} aria-hidden="true" />}
      <span className="package-name">{label}</span>
      {note?.audience && <span className={`package-note ${note.audience}`}>{note.audience === 'agent' ? 'Agent input' : 'Hidden'}</span>}
      <span className="package-size">{folder.count}</span>
    </button>
    return expanded ? [row, ...folderRows(folder, depth + 1), ...folder.files.map(item => fileRow(item, depth + 1))] : [row]
  })

  return <div className="package-browser">
    <nav className="package-tree" aria-label="Package files">
      <label className="package-filter"><Search size={14} aria-hidden="true" />
        <input type="search" value={filter} onChange={event => setFilter(event.target.value)} placeholder={`Filter ${files.length} files`} aria-label="Filter files" />
      </label>
      <div className="package-rows">
        {query ? <>
          {matches.map(item => fileRow(item, 0, true))}
          {!matches.length && <p className="package-empty">No files match “{filter}”.</p>}
        </> : <>{folderRows(tree, 0)}{tree.files.map(item => fileRow(item, 0))}</>}
      </div>
    </nav>
    <section className="package-viewer" aria-label="File preview">
      {file ? <FileViewer key={file.path} file={file} known={byPath} fileUrl={fileUrl} onOpen={choose} actions={actions} />
        : <p className="package-empty">Select a file to preview it.</p>}
    </section>
  </div>
}

function FileViewer({ file, known, fileUrl, onOpen, actions }: {
  file: PackageFile
  known: ReadonlyMap<string, PackageFile>
  fileUrl: (path: string, playback?: boolean) => string
  onOpen: (path: string) => void
  actions?: (file: PackageFile) => ReactNode
}) {
  const kind = kindOf(file.path)
  const textual = ['markdown', 'json', 'jsonl', 'text'].includes(kind)
  const url = fileUrl(file.path)
  const content = useQuery({
    queryKey: ['package-file', url, file.bytes],
    queryFn: async () => {
      const response = await fetch(url)
      if (!response.ok) throw new Error(`Could not read ${file.path} (${response.status})`)
      return response.text()
    },
    enabled: textual && file.bytes <= TEXT_LIMIT,
  })
  const slash = file.path.lastIndexOf('/')
  return <>
    <header className="package-viewer-head">
      <div className="package-path">{slash >= 0 && <span>{file.path.slice(0, slash + 1)}</span>}<strong>{file.path.slice(slash + 1)}</strong></div>
      <span className="package-size">{formatBytes(file.bytes)}</span>
      <div className="package-actions">
        {actions?.(file)}
        <a className="button secondary compact" href={url} target="_blank" rel="noreferrer"><ExternalLink size={14} />Open raw</a>
      </div>
    </header>
    <div className="package-viewer-body">
      {textual && file.bytes > TEXT_LIMIT ? <p className="package-empty">This file is {formatBytes(file.bytes)}; open it raw to read it.</p>
        : content.isPending && textual ? <p className="package-empty">Loading…</p>
        : content.error ? <p className="inline-error">{content.error.message}</p>
        : kind === 'markdown' ? <MarkdownView text={content.data ?? ''} path={file.path} known={known} fileUrl={fileUrl} onOpen={onOpen} />
        : kind === 'json' ? <pre className="code-view">{prettyJson(content.data ?? '')}</pre>
        : kind === 'jsonl' ? <JsonLines text={content.data ?? ''} />
        : kind === 'text' ? <pre className="code-view">{content.data}</pre>
        : kind === 'image' ? <figure className="image-view"><img src={url} alt={file.path} /></figure>
        : kind === 'video' ? <figure className="media-view"><video controls preload="metadata" src={fileUrl(file.path, /\.(mkv|mov)$/i.test(file.path))} />
            {/\.(mkv|mov)$/i.test(file.path) && <figcaption>Playback uses a browser-compatible copy; the original file is unchanged.</figcaption>}</figure>
        : kind === 'audio' ? <figure className="media-view"><audio controls preload="metadata" src={url} /></figure>
        : <p className="package-empty">No preview for this file type. Use “Open raw” to download it.</p>}
    </div>
  </>
}

function prettyJson(text: string): string {
  try { return JSON.stringify(JSON.parse(text), null, 2) } catch { return text }
}

function JsonLines({ text }: { text: string }) {
  const lines = text.split('\n').filter(line => line.trim())
  return <>
    <p className="package-caption">{lines.length} line{lines.length === 1 ? '' : 's'}{lines.length > LINE_LIMIT ? `; showing the first ${LINE_LIMIT}` : ''}</p>
    <pre className="code-view">{lines.slice(0, LINE_LIMIT).join('\n')}</pre>
  </>
}

export function MarkdownView({ text, path, known, fileUrl, onOpen }: {
  text: string; path: string; known: ReadonlyMap<string, PackageFile>
  fileUrl: (path: string) => string; onOpen: (path: string) => void
}) {
  const container = useRef<HTMLDivElement>(null)
  // Callers pass a fresh fileUrl each render; only content changes should re-render (and reset) the document.
  const urlFor = useRef(fileUrl)
  urlFor.current = fileUrl
  const markup = useMemo(() => ({ __html: renderMarkdown(text, path, new Set(known.keys()), target => urlFor.current(target)) }), [text, path, known])
  const click = (event: MouseEvent<HTMLDivElement>) => {
    const link = (event.target as HTMLElement).closest('a')
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey) return
    const target = link.getAttribute('data-package-path')
    const href = link.getAttribute('href') ?? ''
    if (target) {
      event.preventDefault()
      onOpen(target)
    } else if (href.startsWith('#')) {
      event.preventDefault()
      container.current?.querySelector(`[id="md-${headingKey(href.slice(1))}"]`)?.scrollIntoView({ block: 'start' })
    }
  }
  return <div ref={container} className="markdown-body" onClick={click} dangerouslySetInnerHTML={markup} />
}
