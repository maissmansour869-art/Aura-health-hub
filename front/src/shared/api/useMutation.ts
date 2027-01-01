import { useRef } from 'react'
import type { ApiRequest } from './client'
import { useAction } from './useAction'

// Keep the same idempotency key when the user retries an unchanged submission.
export function useMutation(request: ApiRequest) {
  const action = useAction()
  const attempt = useRef<{ signature: string; key: string; file?: File } | null>(null)

  function save<T = unknown>(path: string, method: 'POST' | 'PATCH', body: object, onSaved: (result: T) => void, file?: File) {
    return action.run(async () => {
      const signature = JSON.stringify([path, method, body])
      if (attempt.current?.signature !== signature || attempt.current.file !== file) {
        attempt.current = { signature, key: crypto.randomUUID(), file }
      }
      let payload = body
      if (file) {
        const multipart = new FormData()
        multipart.append('data', JSON.stringify(body))
        multipart.append('file', file)
        payload = multipart
      }
      const result = await request<T>(path, { method, body: payload, idempotencyKey: attempt.current.key })
      attempt.current = null
      onSaved(result)
    })
  }

  return { busy: action.busy, error: action.error, save }
}
