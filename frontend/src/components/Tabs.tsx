import { useId, type ReactNode } from 'react'

type TabItem<T extends string> = { id: T; label: string; content?: ReactNode; className?: string }

/** Roving focus keeps a long stage track to one keyboard stop. */
export function Tabs<T extends string>({ label, items, value, onChange, className, panelId }: {
  label: string
  items: TabItem<T>[]
  value: T
  onChange: (value: T) => void
  className: string
  panelId?: string
}) {
  const id = useId()
  return <nav className={className} role="tablist" aria-label={label}>
    {items.map((item, index) => <button
      key={item.id}
      id={`${id}-${item.id}`}
      type="button"
      role="tab"
      aria-label={item.label}
      title={item.label}
      aria-selected={value === item.id}
      aria-controls={panelId}
      tabIndex={value === item.id ? 0 : -1}
      className={`${item.className ?? ''} ${value === item.id ? 'selected' : ''}`}
      onClick={() => onChange(item.id)}
      onKeyDown={(event) => {
        const next = event.key === 'ArrowRight' ? (index + 1) % items.length
          : event.key === 'ArrowLeft' ? (index - 1 + items.length) % items.length
            : event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : -1
        if (next < 0) return
        event.preventDefault()
        onChange(items[next].id)
        document.getElementById(`${id}-${items[next].id}`)?.focus()
      }}
    >{item.content ?? item.label}</button>)}
  </nav>
}
