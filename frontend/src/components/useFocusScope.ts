import { useEffect, useRef } from 'react'

/** Keep dialogs usable with the keyboard and return to the opening control. */
export function useFocusScope(active: boolean, onClose: () => void) {
  const ref = useRef<HTMLDivElement>(null)
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    if (!active || !ref.current) return
    const root = ref.current
    const previous = document.activeElement as HTMLElement | null
    const overflow = document.body.style.overflow
    const controls = () => [...root.querySelectorAll<HTMLElement>('button, a[href], input, select, textarea, iframe, [tabindex="0"]')]
      .filter((element) => !element.hasAttribute('disabled') && element.getAttribute('tabindex') !== '-1' && element.getClientRects().length > 0)
    document.body.style.overflow = 'hidden'
    ;(root.querySelector<HTMLElement>('input:not([disabled]), textarea:not([disabled])') ?? controls()[0] ?? root).focus()
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); close.current(); return }
      if (event.key !== 'Tab') return
      const items = controls()
      const first = items[0]
      const last = items.at(-1)
      if (!first) { event.preventDefault(); root.focus(); return }
      if (event.shiftKey && (document.activeElement === first || !root.contains(document.activeElement))) {
        event.preventDefault(); last?.focus()
      } else if (!event.shiftKey && (document.activeElement === last || !root.contains(document.activeElement))) {
        event.preventDefault(); first.focus()
      }
    }
    document.addEventListener('keydown', handleKey)
    return () => {
      document.body.style.overflow = overflow
      document.removeEventListener('keydown', handleKey)
      if (previous?.isConnected) previous.focus()
    }
  }, [active])
  return ref
}
