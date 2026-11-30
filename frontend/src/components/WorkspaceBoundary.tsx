import { Component, type ReactNode } from 'react'
import { CircleAlert, RotateCcw } from 'lucide-react'

/** A failed lazy chunk must not turn the whole workbench into a blank page. */
export class WorkspaceBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() { return { failed: true } }

  render() {
    if (!this.state.failed) return this.props.children
    return <div className="error-state" role="alert">
      <CircleAlert size={26} />
      <div>
        <strong>This workspace could not be opened</strong>
        <p>The interface may have been updated. Reload to try again. Saved builds remain available.</p>
        <button className="button primary" onClick={() => window.location.reload()}><RotateCcw size={16} />Reload workspace</button>
      </div>
    </div>
  }
}
