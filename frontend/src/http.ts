type ErrorBody = { detail?: unknown; message?: unknown } | null
type ErrorMessage = (body: ErrorBody) => unknown

const defaultErrorMessage: ErrorMessage = body => body?.detail || body?.message

export async function requestJson<T>(path: string, init?: RequestInit, errorMessage: ErrorMessage = defaultErrorMessage): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(String(errorMessage(body) || `Request failed (${response.status})`))
  }
  return response.json() as Promise<T>
}

export async function requestText(path: string, signal?: AbortSignal): Promise<string> {
  const response = await fetch(path, signal ? { signal } : undefined)
  if (!response.ok) throw new Error(`Artifact failed to load (${response.status})`)
  return response.text()
}

export function validationErrorMessage(body: ErrorBody): string {
  const detail = body?.detail
  return typeof detail === 'string' ? detail
    : Array.isArray(detail) ? detail.map((item: { msg?: string }) => item.msg).filter(Boolean).join('; ') : ''
}
