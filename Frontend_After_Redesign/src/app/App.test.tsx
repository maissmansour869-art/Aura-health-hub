import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import i18n from 'i18next'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { SessionProvider } from '../features/identity-tenant/session'
import '../shared/i18n'
import { App } from './App'

beforeEach(async () => { await i18n.changeLanguage('en') })
afterEach(cleanup)

// Provide the native dialog methods omitted by this jsdom version.
if (typeof HTMLDialogElement.prototype.showModal !== 'function') {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value: function (this: HTMLDialogElement) { this.open = true } },
    close: { configurable: true, value: function (this: HTMLDialogElement) { this.open = false } },
  })
}

// Submit the sign-in form using the test-only credentials.
async function submitLogin(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText('Email'), 'ui-test@example.invalid')
  await user.type(screen.getByLabelText('Password'), 'test-only')
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
}

it('completes MFA, rotates the token, and exposes sessions only through account and security', async () => {
  const calls: Array<{ url: string; authorization: string | null; body?: BodyInit | null }> = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    calls.push({ url: String(url), authorization: new Headers(init?.headers).get('Authorization'), body: init?.body })
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'pending', mfa_required: true })
    if (url === '/api/v1/auth/mfa/verify/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Doctor'], patient_uuid: null })
    if (url === '/api/v1/auth/sessions/') return Response.json([{
      issued_at: '2026-12-01T10:00:00Z', last_activity_at: '2026-12-01T10:01:00Z', expires_at: '2026-12-01T11:00:00Z',
    }])
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter initialEntries={['/login']}><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await user.type(await screen.findByLabelText('Six-digit code'), '١٢٣٤٥٦')
  await user.click(screen.getByRole('button', { name: 'Verify' }))
  await screen.findByRole('heading', { name: 'Doctor' })
  const content = screen.getByRole('main')
  expect(within(content).queryByText('Sessions')).toBeNull()
  expect(calls.some(item => item.url.endsWith('/sessions/'))).toBe(false)
  await user.click(screen.getByText('Account and security'))
  await user.click(screen.getByRole('link', { name: 'Sessions' }))
  expect(await screen.findByRole('table', { name: 'Sessions' })).toBeTruthy()
  expect(calls).toContainEqual({ url: '/api/v1/auth/mfa/verify/', authorization: 'Bearer pending', body: JSON.stringify({ code: '123456' }) })
  expect(calls.filter(item => item.url === '/api/v1/auth/me/').map(item => item.authorization)).toEqual(['Bearer active'])
  expect(calls).toContainEqual({ url: '/api/v1/auth/sessions/', authorization: 'Bearer active', body: undefined })
})

it('offers only assigned workspaces when multiple roles are returned', async () => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Doctor', 'Tenant Administrator'] })
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  expect(await screen.findByRole('link', { name: 'Doctor' })).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Tenant administrator' })).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'System administrator' })).toBeNull()
})

it('guides an already enrolled user back to verification without fetching the identity', async () => {
  const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'pending', mfa_required: true })
    if (url === '/api/v1/auth/mfa/enroll/') return Response.json({
      error: { code: 'ALREADY_EXISTS' },
    }, { status: 409 })
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/v1/auth/login/'])
  await user.click(await screen.findByRole('button', { name: 'Set up an authenticator for the first time' }))
  await user.click(screen.getByRole('button', { name: 'Start authenticator setup' }))
  expect(await screen.findByText(/An authenticator is already set up/)).toBeTruthy()
  expect(screen.getByLabelText('Six-digit code')).toBeTruthy()
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/v1/auth/login/', '/api/v1/auth/mfa/enroll/'])
})

it('loads the patient record returned in the identity without asking for its UUID', async () => {
  const uuid = 'ac7b8282-a25b-4c30-8f02-d94cfa975f26'
  const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Patient'], patient_uuid: uuid })
    if (url === '/api/v1/patients/' + uuid + '/') return Response.json({
      public_uuid: uuid, full_name: 'Test fixture', date_of_birth: '1997-03-20', gender: 'female', phone: '201-555-0110',
    })
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  const nav = await screen.findByRole('navigation')
  await user.click(within(nav).getByRole('link', { name: 'My basic details' }))
  expect(await screen.findByRole('heading', { name: 'Test fixture' })).toBeTruthy()
  expect(screen.queryByRole('textbox', { name: 'Patient public UUID' })).toBeNull()
  expect(fetcher.mock.calls.some(([url]) => url === '/api/v1/patients/' + uuid + '/')).toBe(true)
})

it('offers patient registration only after a successful search returns no matches', async () => {
  const patient = {
    public_uuid: 'ac7b8282-a25b-4c30-8f02-d94cfa975f26', full_name: 'Existing patient',
    date_of_birth: '1997-03-20', gender: 'female', phone: '201-555-0110',
  }
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Doctor'] })
    if (url === '/api/v1/patients/search/') {
      const { full_name } = JSON.parse(String(init?.body))
      if (full_name === 'Unavailable search') {
        return Response.json({ error: { code: 'SERVICE_UNAVAILABLE' } }, { status: 503 })
      }
      return Response.json(full_name === patient.full_name ? [patient] : [])
    }
    if (url === `/api/v1/patients/${patient.public_uuid}/`) return Response.json(patient)
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await screen.findByRole('heading', { name: 'Doctor' })
  expect(screen.queryByRole('link', { name: 'Register patient' })).toBeNull()

  const name = screen.getByLabelText('Full name')
  await user.type(name, 'Unavailable search')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  await screen.findByText('The service is temporarily unavailable.')
  expect(screen.queryByRole('link', { name: 'Register patient' })).toBeNull()

  await user.clear(name)
  await user.type(name, patient.full_name)
  await user.click(screen.getByRole('button', { name: 'Search' }))
  const details = await screen.findByRole('link', { name: 'View details' })
  expect(screen.queryByRole('link', { name: 'Register patient' })).toBeNull()
  await user.click(details)
  await screen.findByRole('heading', { name: patient.full_name })

  await user.click(within(screen.getByRole('navigation')).getByRole('link', { name: 'Patient search' }))
  await user.type(screen.getByLabelText('Full name'), 'No matching patient')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  await screen.findByText('No records matched these criteria.')
  await user.click(screen.getByRole('link', { name: 'Register patient' }))
  expect(await screen.findByRole('button', { name: 'Register patient' })).toBeTruthy()
})

it.each([false, true])('completes facility onboarding without creating a duplicate facility (retry: %s)', async retry => {
  const facility = {
    public_uuid: 'ac7b8282-a25b-4c30-8f02-d94cfa975f26', name: 'Test clinic', tenant_type: 'Clinic',
    status: 'Active', session_timeout_min: 30, max_failed_attempts: 4,
  }
  const writes: Array<{ url: string; body: Record<string, unknown> }> = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['System Administrator'] })
    if (url === '/api/v1/roles/') return Response.json([
      { role_id: 2, name: 'Doctor' }, { role_id: 13, name: 'Tenant Administrator' },
    ])
    if (url === '/api/v1/tenants/' && init?.method !== 'POST') {
      return Response.json(writes.length ? [facility] : [])
    }
    if (url === '/api/v1/tenants/' || url === '/api/v1/users/') {
      writes.push({ url, body: JSON.parse(String(init?.body)) })
      if (url === '/api/v1/tenants/') return Response.json(facility, { status: 201 })
      if (retry && writes.length === 2) {
        return Response.json({ error: { code: 'ALREADY_EXISTS' } }, { status: 409 })
      }
      return Response.json({ tenant_uuid: facility.public_uuid }, { status: 201 })
    }
    return new Response(null, { status: 404 })
  })

  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await user.click(await screen.findByRole('link', { name: /^Facilities$/ }))
  await user.click(await screen.findByRole('button', { name: 'Create facility' }))
  const dialog = within(screen.getByRole('dialog'))
  await user.type(dialog.getByLabelText('Facility name'), facility.name)
  await user.selectOptions(dialog.getByLabelText('Facility type'), facility.tenant_type)
  await user.type(dialog.getByLabelText('Inactivity timeout in minutes'), '30')
  await user.type(dialog.getByLabelText('Maximum failed attempts'), '4')
  await user.type(dialog.getByLabelText('Email'), 'first@example.invalid')
  await user.type(dialog.getByLabelText('Initial password'), 'test-only')
  await user.click(dialog.getByRole('button', { name: 'Save' }))

  const completed = 'The facility and its first administrator were created.'
  if (retry) {
    await dialog.findByText('A matching record or setting already exists.')
    expect(screen.queryByText(completed)).toBeNull()
    expect(dialog.queryByLabelText('Facility name')).toBeNull()
    await user.click(dialog.getByRole('button', { name: 'Close' }))
    await user.click(screen.getByRole('button', { name: 'Complete facility setup' }))
    const reopened = within(screen.getByRole('dialog'))
    expect((reopened.getByLabelText('Initial password') as HTMLInputElement).value).toBe('')
    await user.type(reopened.getByLabelText('Email'), 'corrected@example.invalid')
    await user.type(reopened.getByLabelText('Initial password'), 'test-only')
    await user.click(reopened.getByRole('button', { name: 'Retry administrator creation' }))
  }

  await screen.findByText(completed)
  expect(writes.map(item => item.url)).toEqual([
    '/api/v1/tenants/', '/api/v1/users/', ...(retry ? ['/api/v1/users/'] : []),
  ])
  expect(writes[0].body).toEqual({ name: 'Test clinic', tenant_type: 'Clinic', session_timeout_min: 30, max_failed_attempts: 4 })
  for (const { body } of writes.slice(1)) {
    expect(body).toMatchObject({ tenant_uuid: facility.public_uuid, role_ids: [13] })
  }
  expect(writes.at(-1)?.body.email).toBe(retry ? 'corrected@example.invalid' : 'first@example.invalid')
})
