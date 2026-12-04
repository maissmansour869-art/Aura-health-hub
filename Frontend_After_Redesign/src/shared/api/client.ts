type ErrorEnvelope = {
  error?: { code?: string; details?: unknown[]; request_id?: string }
}

export class ApiError extends Error {
  // Store the structured status and support metadata for a failed API request.
  constructor(
    readonly status: number,
    readonly code: string,
    readonly details: unknown[] = [],
    readonly requestId?: string,
    readonly retryAfter?: number,
    readonly duplicateReviewToken?: string,
  ) {
    super(code)
    this.name = 'ApiError'
  }
}

export type RequestOptions = {
  method?: 'GET' | 'POST' | 'PATCH'
  body?: unknown
  signal?: AbortSignal
  idempotencyKey?: string
  duplicateReviewToken?: string
}

// Send a same-origin REST request and normalize server errors.
export async function apiRequest<T>(path: string, options: RequestOptions = {}, token?: string) {
  const headers = new Headers({ Accept: 'application/json' })
  if (token) headers.set('Authorization', 'Bearer ' + token)
  if (options.body !== undefined) headers.set('Content-Type', 'application/json')
  if (options.idempotencyKey) headers.set('Idempotency-Key', options.idempotencyKey)
  if (options.duplicateReviewToken) headers.set('Duplicate-Review-Token', options.duplicateReviewToken)
  const response = await fetch('/api/v1/' + path, {
    method: options.method ?? 'GET',
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    signal: options.signal,
    cache: 'no-store',
    credentials: 'omit',
    redirect: 'error',
    headers,
  })
  if (!response.ok) {
    const data = await response.json().catch(() => ({})) as ErrorEnvelope | null
    const problem = data?.error
    const header = response.headers.get('Retry-After')
    const delay = header === null ? undefined : Number(header)
    throw new ApiError(
      response.status,
      problem?.code ?? 'REQUEST_FAILED',
      Array.isArray(problem?.details) ? problem.details : [],
      problem?.request_id ?? response.headers.get('X-Request-ID') ?? undefined,
      delay !== undefined && Number.isFinite(delay) ? delay : undefined,
      response.headers.get('Duplicate-Review-Token') ?? undefined,
    )
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export type ApiRequest = <T>(path: string, options?: RequestOptions) => Promise<T>

// Validate the public UUID format before composing a resource path.
export const isPublicUuid = (value: string) =>
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
