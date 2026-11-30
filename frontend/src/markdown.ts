import DOMPurify from 'dompurify'
import { marked } from 'marked'

/** Resolve a relative reference against a package directory; null for external or absolute targets. */
export function resolveRelative(directory: string, reference: string): string | null {
  if (!reference || reference.startsWith('#') || reference.startsWith('/') || /^[a-z][a-z0-9+.-]*:/i.test(reference)) return null
  let target = reference.split('#')[0].split('?')[0]
  try { target = decodeURIComponent(target) } catch { /* keep the literal reference */ }
  const parts = directory ? directory.split('/') : []
  for (const part of target.split('/')) {
    if (!part || part === '.') continue
    if (part === '..') {
      if (!parts.length) return null
      parts.pop()
    } else parts.push(part)
  }
  return parts.length ? parts.join('/') : null
}

export function headingKey(text: string): string {
  let value = text
  try { value = decodeURIComponent(text) } catch { /* keep the literal text */ }
  return value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
}

/**
 * Render package Markdown to sanitized HTML. Relative images and links resolve inside the
 * package; links to known package files carry `data-package-path` so the viewer can open them.
 */
export function renderMarkdown(text: string, path: string, known: ReadonlySet<string>, fileUrl: (path: string) => string): string {
  const html = marked.parse(text, { async: false, gfm: true }) as string
  const template = document.createElement('template')
  template.innerHTML = DOMPurify.sanitize(html)
  const directory = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : ''
  for (const image of Array.from(template.content.querySelectorAll('img'))) {
    const resolved = resolveRelative(directory, image.getAttribute('src') ?? '')
    if (resolved) image.setAttribute('src', fileUrl(resolved))
    const height = Number(image.getAttribute('height'))
    if (height > 0) { image.style.maxHeight = `${height}px`; image.removeAttribute('height') }
    image.setAttribute('loading', 'lazy')
  }
  for (const link of Array.from(template.content.querySelectorAll('a[href]'))) {
    const href = link.getAttribute('href') ?? ''
    if (href.startsWith('#')) continue
    const resolved = resolveRelative(directory, href)
    const isFolder = !!resolved && [...known].some(path => path.startsWith(`${resolved}/`))
    if (resolved && isFolder) {
      // Folders open in the browser at their representative file; there is no raw folder URL.
      link.setAttribute('href', '#')
      link.setAttribute('data-package-path', resolved)
    } else if (resolved && known.has(resolved)) {
      link.setAttribute('href', fileUrl(resolved))
      link.setAttribute('data-package-path', resolved)
    } else {
      if (resolved) link.setAttribute('href', fileUrl(resolved))
      link.setAttribute('target', '_blank')
      link.setAttribute('rel', 'noreferrer')
    }
  }
  for (const heading of Array.from(template.content.querySelectorAll('h1, h2, h3, h4, h5, h6'))) {
    heading.id = `md-${headingKey(heading.textContent ?? '')}`
  }
  for (const table of Array.from(template.content.querySelectorAll('table'))) {
    const wrapper = document.createElement('div')
    wrapper.className = 'markdown-table'
    table.replaceWith(wrapper)
    wrapper.append(table)
  }
  return template.innerHTML
}
