import { useEffect, useState } from 'react'
import type { ApiRequest } from './client'

// Load a protected resource and cancel superseded reads.
export function useResource<T>(request: ApiRequest, path: string | null) {
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<{ path: string; revision: number; request: ApiRequest; data?: T; error?: unknown }>()

  useEffect(() => {
    if (path === null) return
    const controller = new AbortController()
    request<T>(path, { signal: controller.signal }).then(
      data => { if (!controller.signal.aborted) setResult({ path, revision, request, data }) },
      error => { if (!controller.signal.aborted) setResult({ path, revision, request, error }) },
    )
    return () => controller.abort()
  }, [path, request, revision])

  const current = result?.path === path && result.revision === revision && result.request === request ? result : undefined
  // Reload the current resource without changing its request path.
  function refresh() { setRevision(value => value + 1) }

  return { data: current?.data, error: current?.error, loading: path !== null && !current, refresh }
}
