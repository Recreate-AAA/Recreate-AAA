import { useState } from 'react'
import { LoaderCircle, Maximize2, Minimize2 } from 'lucide-react'
import { useFocusScope } from './useFocusScope'

/** Expanding changes only the surround: the running game keeps its iframe. */
export function GameFrame({ src, title, sandbox }: { src: string; title: string; sandbox?: string }) {
  const [loadedUrl, setLoadedUrl] = useState('')
  const [expanded, setExpanded] = useState(false)
  const ref = useFocusScope(expanded, () => setExpanded(false))
  return <div ref={ref} className={`game-frame ${expanded ? 'expanded' : ''}`} role={expanded ? 'dialog' : undefined} aria-modal={expanded || undefined} aria-label={expanded ? title : undefined}>
    <div className="game-frame-toolbar">
      <span>{loadedUrl === src ? 'Click the game to take control' : 'Opening your game…'}</span>
      <button type="button" className="button compact" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        {expanded ? <Minimize2 size={15} /> : <Maximize2 size={15} />}{expanded ? 'Exit focus' : 'Focus mode'}
      </button>
    </div>
    <div className="game-frame-screen">
      {loadedUrl !== src && <div className="game-frame-loading" role="status"><LoaderCircle size={24} className="spin" /><span>Loading preview…</span></div>}
      <iframe src={src} title={title} sandbox={sandbox} allowFullScreen onLoad={() => setLoadedUrl(src)} />
    </div>
  </div>
}
