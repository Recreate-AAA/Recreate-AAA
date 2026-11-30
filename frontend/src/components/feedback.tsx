import { CircleAlert, LoaderCircle } from 'lucide-react'

export function LoadingState({ compact = false }: { compact?: boolean }) {
  return <div className={`loading-state ${compact ? 'compact' : ''}`} role="status" aria-live="polite"><LoaderCircle className="spin" size={22} /><span>Reading workspace…</span></div>
}
export function ErrorState({ error, onRetry, compact = false }: { error: Error; onRetry: () => void; compact?: boolean }) {
  return <div className={`error-state ${compact ? 'compact' : ''}`} role="alert"><CircleAlert size={24} /><div><strong>Workspace could not be read</strong><p>{error.message}</p><button className="button secondary" onClick={onRetry}>Try again</button></div></div>
}
