import { describe, expect, it, vi } from 'vitest'
import { apiRequest } from './client'

describe('REST client', () => {
  it('sends bearer and UUID retry headers with JSON and without cookies', async () => {
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ public_uuid: 'a' }), { status: 201 }),
    )
    await apiRequest('patients/', { method: 'POST', body: { full_name: 'test only' }, idempotencyKey: 'key' }, 'test-token')
    const [url, options] = fetcher.mock.calls[0]
    expect(url).toBe('/api/v1/patients/')
    expect(new Headers(options?.headers).get('Authorization')).toBe('Bearer test-token')
    expect(new Headers(options?.headers).get('Idempotency-Key')).toBe('key')
    expect(options).toMatchObject({ credentials: 'omit', cache: 'no-store', method: 'POST' })
  })

  it('preserves API codes, request identifiers and retry delay without exposing server messages', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(
      JSON.stringify({ error: { code: 'RATE_LIMITED', message: 'not rendered', request_id: 'ticket' } }),
      { status: 429, headers: { 'Retry-After': '12' } },
    ))
    await expect(apiRequest('patients/search/')).rejects.toMatchObject({
      code: 'RATE_LIMITED', message: 'RATE_LIMITED', requestId: 'ticket', retryAfter: 12,
    })
  })

  it('handles the empty logout response', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(null, { status: 204 }))
    await expect(apiRequest('auth/logout/', { method: 'POST', body: {} })).resolves.toBeUndefined()
  })

  it('downloads attachments using the bearer session and returns binary data', async () => {
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('%PDF-test', { headers: {
        'Content-Type': 'application/pdf',
        'Content-Disposition': "attachment; filename*=utf-8''Lab%20r%C3%A9sultat.pdf",
      } }),
    )
    const file = await apiRequest<File>('attachments/test/', { responseType: 'blob' }, 'test-token')
    const [url, options] = fetcher.mock.calls[0]
    expect(url).toBe('/api/v1/attachments/test/')
    expect(new Headers(options?.headers).get('Authorization')).toBe('Bearer test-token')
    expect(options).toMatchObject({ method: 'GET', cache: 'no-store', credentials: 'omit' })
    expect(file.name).toBe('Lab résultat.pdf')
    expect(file.type).toBe('application/pdf')
    expect(file.size).toBe('%PDF-test'.length)
  })

  it('carries duplicate review proof in headers while preserving the original registration body', async () => {
    const body = { full_name: 'test only' }
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(Response.json(
      { error: { code: 'DUPLICATE_PATIENT', details: [] } },
      { status: 409, headers: { 'Duplicate-Review-Token': 'test-proof' } },
    )).mockResolvedValueOnce(Response.json({ public_uuid: 'test-uuid' }, { status: 201 }))

    await expect(apiRequest('patients/', { method: 'POST', body, idempotencyKey: 'key' })).rejects.toMatchObject({
      code: 'DUPLICATE_PATIENT', duplicateReviewToken: 'test-proof',
    })
    await apiRequest('patients/', { method: 'POST', body, idempotencyKey: 'key', duplicateReviewToken: 'test-proof' })
    const [, options] = fetcher.mock.calls[1]
    expect(new Headers(options?.headers).get('Duplicate-Review-Token')).toBe('test-proof')
    expect(new Headers(options?.headers).get('Idempotency-Key')).toBe('key')
    expect(options?.body).toBe(JSON.stringify(body))
  })
})
