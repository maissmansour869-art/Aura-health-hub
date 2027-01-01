import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
  expect(screen.queryByRole('button', { name: 'View clinical entry sources' })).toBeNull()
  expect(fetcher.mock.calls.some(([url]) => String(url).endsWith('/timeline/'))).toBe(false)
})

it('offers patient registration only after a successful search returns no matches', async () => {
  const patient = {
    public_uuid: 'ac7b8282-a25b-4c30-8f02-d94cfa975f26', full_name: 'Existing patient',
    date_of_birth: '1997-03-20', gender: 'female', phone: '201-555-0110',
  }
  const encounterWrites: Array<{ key: string | null; body: unknown }> = []
  const codeSet = 'e4e6f4a8-e18c-46c0-aa1b-9053500b1c19'
  const code = '7bdc8e89-8a97-4c12-979b-d5ee5ab96cc2'
  const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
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
    if (url === `/api/v1/patients/${patient.public_uuid}/encounters/`) {
      encounterWrites.push({ key: new Headers(init?.headers).get('Idempotency-Key'), body: JSON.parse(String(init?.body)) })
      if (encounterWrites.length === 1) return Response.json({ error: { code: 'AUDIT_PENDING' } }, { status: 503 })
      return Response.json({}, { status: 201 })
    }
    if (url === '/api/v1/reference-code-sets/') return Response.json([{ uuid: codeSet, name: 'Test codes', version: '1' }])
    if (url === `/api/v1/reference-code-sets/${codeSet}/codes/`) {
      return Response.json([{ uuid: code, code: 'TEST', display_name: 'Synthetic procedure', active: true }])
    }
    const timeline = `/api/v1/patients/${patient.public_uuid}/timeline/`
    if (String(url).startsWith(timeline + '?')) {
      const filters = new URLSearchParams(String(url).split('?')[1])
      return Response.json({ entries: filters.get('type') === 'allergy' ? [
        { entry_type: 'allergy', clinical_date: '2026-11-18', tenant_id: 1, facility_name: 'West Clinic', clinician_name: 'Dr West' },
      ] : [] })
    }
    if (url === timeline) return Response.json({
      patient_uuid: patient.public_uuid,
      entries: [
        { entry_type: 'encounter', clinical_date: '2026-11-17', tenant_id: 2, facility_name: 'East Clinic', clinician_name: 'Dr East',
          content: { complaint: 'Test timeline encounter' } },
        { entry_type: 'allergy', clinical_date: '2026-11-18', tenant_id: 1, facility_name: 'West Clinic', clinician_name: 'Dr West' },
      ],
    })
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
  await user.click(screen.getByRole('button', { name: 'View clinical entry sources' }))
  const sources = await screen.findByRole('list', { name: 'Clinical entry sources' })
  const [allergy, encounter] = within(sources).getAllByRole('listitem')
  expect(within(allergy).getByRole('heading', { name: 'Allergy' })).toBeTruthy()
  expect(within(allergy).getByText('West Clinic')).toBeTruthy()
  expect(within(encounter).getByText('Dr East')).toBeTruthy()
  await user.click(within(encounter).getByText('Encounter'))
  expect(encounter.querySelector('details')?.open).toBe(true)
  expect(within(encounter).getByText('Test timeline encounter')).toBeTruthy()
  await user.selectOptions(screen.getByLabelText('Originating facility'), '1')
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-11-18' } })
  fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-11-17' } })
  await user.click(screen.getByRole('button', { name: 'Apply filters' }))
  expect(screen.getByText('The start must be on or before the end.')).toBeTruthy()
  fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-11-18' } })
  await user.selectOptions(screen.getByLabelText('Entry type'), 'encounter')
  await user.click(screen.getByRole('button', { name: 'Apply filters' }))
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url ===
    `/api/v1/patients/${patient.public_uuid}/timeline/?type=encounter&facility=1&date_from=2026-11-18&date_to=2026-11-18`)).toBe(true))
  await user.selectOptions(screen.getByLabelText('Entry type'), 'allergy')
  await user.click(screen.getByRole('button', { name: 'Apply filters' }))
  const filteredSources = await screen.findByRole('list', { name: 'Clinical entry sources' })
  expect(within(filteredSources).getAllByRole('listitem')).toHaveLength(1)
  expect(within(filteredSources).getByText('Dr West')).toBeTruthy()
  await user.click(screen.getByRole('button', { name: 'Clear filters' }))
  expect(within(screen.getByRole('list', { name: 'Clinical entry sources' })).getByText('Dr East')).toBeTruthy()
  expect(within(screen.getByRole('navigation')).queryByRole('link', { name: 'Merge patient records' })).toBeNull()
  await user.click(screen.getByRole('button', { name: 'Add encounter' }))
  fireEvent.change(screen.getByLabelText('Encounter date'), { target: { value: '2026-11-18' } })
  await user.type(screen.getByLabelText('Chief complaint'), 'Follow-up')
  await user.type(screen.getByLabelText('Treatment plan'), 'Review')
  await user.click(screen.getByRole('button', { name: 'Add vital sign' }))
  await user.type(screen.getByLabelText('Measurement type'), 'Temperature')
  await user.type(screen.getByLabelText('Measurement value'), '37.5')
  await user.type(screen.getByLabelText('Unit'), 'C')
  await user.click(screen.getByRole('button', { name: 'Add diagnosis' }))
  await user.type(screen.getByLabelText('Diagnosis description'), 'Test diagnosis')
  await user.type(screen.getByLabelText('Diagnosis status'), 'Active')
  await user.click(screen.getByRole('button', { name: 'Add history' }))
  const history = within(screen.getByRole('group', { name: 'History item 1' }))
  await user.selectOptions(history.getByLabelText('History type'), 'social')
  await user.type(history.getByLabelText('Description'), 'Synthetic history')
  await user.click(screen.getByRole('button', { name: 'Add procedure' }))
  const procedure = within(screen.getByRole('group', { name: 'Procedure 1' }))
  await user.type(procedure.getByLabelText('Procedure name'), 'Test procedure')
  await user.type(procedure.getByLabelText('Description'), 'Synthetic notes')
  fireEvent.change(procedure.getByLabelText('Procedure date'), { target: { value: '2026-11-18' } })
  await user.click(procedure.getByRole('button', { name: 'Reference codes' }))
  await procedure.findByRole('option', { name: 'Test codes · 1' })
  await user.selectOptions(procedure.getByLabelText('Reference code sets'), codeSet)
  await user.click(await procedure.findByRole('button', { name: /TEST · Synthetic procedure/ }))
  await user.click(screen.getByRole('button', { name: 'Save encounter' }))
  await screen.findByText('The save is pending. Retry the same submission.')
  await user.click(screen.getByRole('button', { name: 'Save encounter' }))
  await screen.findByText('Encounter saved.')
  expect(encounterWrites[0]).toEqual({ key: expect.any(String), body: {
    encounter_date: '2026-11-18', complaint: 'Follow-up', treatment_plan: 'Review',
    vitals: [{ type: 'Temperature', value: 37.5, unit: 'C' }],
    diagnoses: [{ description: 'Test diagnosis', diagnosis_status: 'Active' }],
    history: [{ history_type: 'social', description: 'Synthetic history' }],
    procedures: [{ procedure_name: 'Test procedure', description: 'Synthetic notes', procedure_date: '2026-11-18', code_uuids: [code] }],
  } })
  expect(encounterWrites[1]).toEqual(encounterWrites[0])

  await user.click(within(screen.getByRole('navigation')).getByRole('link', { name: 'Patient search' }))
  await user.type(screen.getByLabelText('Full name'), 'No matching patient')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  await screen.findByText('No records matched these criteria.')
  await user.click(screen.getByRole('link', { name: 'Register patient' }))
  expect(await screen.findByRole('button', { name: 'Register patient' })).toBeTruthy()
}, 30000)

it('reviews a tenant patient merge, retries the same operation and renders its receipt', async () => {
  const source = 'ac7b8282-a25b-4c30-8f02-d94cfa975f26'
  const target = '590d3830-4b13-42cb-bb37-8b2f80ebef45'
  const reference = '91cee4d9-08ac-4092-afea-e5ca663d8f78'
  const reason = 'Confirmed duplicate registration'
  const writes: Array<{ key: string | null; body: unknown }> = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Tenant Administrator'] })
    if (url === '/api/v1/patient-merges/' && init?.method === 'POST') {
      const headers = new Headers(init.headers)
      expect(headers.get('Authorization')).toBe('Bearer active')
      writes.push({ key: headers.get('Idempotency-Key'), body: JSON.parse(String(init.body)) })
      if (writes.length === 1) return Response.json({ error: { code: 'PATIENT_MERGE_PENDING' } }, { status: 503 })
      return Response.json({ uuid: reference, source_public_uuid: source, target_public_uuid: target,
        status: 'merged', merged_at: '2026-11-20T08:30:00Z' }, { status: 201 })
    }
    return new Response(null, { status: 404 })
  })

  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  const nav = within(await screen.findByRole('navigation'))
  expect(nav.queryByRole('link', { name: 'Reverse patient merge' })).toBeNull()
  await user.click(nav.getByRole('link', { name: 'Merge patient records' }))
  await user.type(screen.getByLabelText('Duplicate record ID'), source)
  const targetInput = screen.getByLabelText('Record to keep ID')
  await user.type(targetInput, source)
  await user.type(screen.getByLabelText('Merge reason'), reason)
  await user.click(screen.getByRole('button', { name: 'Review merge' }))
  expect(screen.getByText('Choose two different patient records.')).toBeTruthy()
  await user.clear(targetInput)
  await user.type(targetInput, target)
  await user.click(screen.getByRole('button', { name: 'Review merge' }))
  const review = within(screen.getByRole('dialog', { name: 'Review merge' }))
  expect(review.getByText(source)).toBeTruthy()
  expect(review.getByText(target)).toBeTruthy()
  expect(review.getByText(reason)).toBeTruthy()
  expect(writes).toHaveLength(0)
  await user.click(review.getByRole('button', { name: 'Confirm merge' }))
  await review.findByText('The merge is awaiting confirmation. Retry the same request.')
  await user.click(review.getByRole('button', { name: 'Confirm merge' }))
  expect(await screen.findByRole('heading', { name: 'Merge receipt' })).toBeTruthy()
  expect(screen.getByText(reference)).toBeTruthy()
  expect(writes[0]).toEqual({ key: expect.any(String), body: {
    source_public_uuid: source, target_public_uuid: target, reason,
  } })
  expect(writes[1]).toEqual(writes[0])
}, 10000)

it('reverses a reviewed merge as a system administrator and retries with the same key', async () => {
  const reference = '91cee4d9-08ac-4092-afea-e5ca663d8f78'
  const source = 'ac7b8282-a25b-4c30-8f02-d94cfa975f26'
  const target = '590d3830-4b13-42cb-bb37-8b2f80ebef45'
  const reason = 'Records belong to different patients'
  const requests: Array<{ key: string | null; body: unknown }> = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['System Administrator'] })
    if (url === `/api/v1/patient-merges/${reference}/reverse/` && init?.method === 'POST') {
      const headers = new Headers(init.headers)
      expect(headers.get('Authorization')).toBe('Bearer active')
      requests.push({ key: headers.get('Idempotency-Key'), body: JSON.parse(String(init.body)) })
      if (requests.length === 1) return Response.json({ error: { code: 'PATIENT_MERGE_PENDING' } }, { status: 503 })
      return Response.json({
        uuid: reference, source_public_uuid: source, target_public_uuid: target,
        status: 'reversed', merged_at: '2026-11-20T08:30:00Z', reversed_at: '2026-11-21T09:00:00Z',
      })
    }
    return new Response(null, { status: 404 })
  })

  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  const nav = within(await screen.findByRole('navigation'))
  expect(nav.queryByRole('link', { name: 'Merge patient records' })).toBeNull()
  await user.click(nav.getByRole('link', { name: 'Reverse patient merge' }))
  const referenceInput = screen.getByLabelText('Merge reference')
  await user.type(referenceInput, 'invalid-reference')
  await user.type(screen.getByLabelText('Reversal reason'), reason)
  await user.click(screen.getByRole('button', { name: 'Review reversal' }))
  expect(screen.getByText('Enter a valid merge reference.')).toBeTruthy()
  await user.clear(referenceInput)
  await user.type(referenceInput, reference.toUpperCase())
  await user.click(screen.getByRole('button', { name: 'Review reversal' }))
  const review = within(screen.getByRole('dialog', { name: 'Review reversal' }))
  expect(review.getByText(reference)).toBeTruthy()
  expect(review.getByText(reason)).toBeTruthy()
  expect(requests).toHaveLength(0)
  await user.click(review.getByRole('button', { name: 'Confirm reversal' }))
  await review.findByText('The merge is awaiting confirmation. Retry the same request.')
  await user.click(review.getByRole('button', { name: 'Confirm reversal' }))
  expect(await screen.findByRole('heading', { name: 'Reversal receipt' })).toBeTruthy()
  expect(screen.getByText('Reversed', { exact: true })).toBeTruthy()
  expect(screen.getByText(source)).toBeTruthy()
  expect(screen.getByText(target)).toBeTruthy()
  expect(screen.getByText('Reversed at')).toBeTruthy()
  expect(requests).toHaveLength(2)
  expect(requests[0]).toEqual({ key: expect.any(String), body: { reason } })
  expect(requests[1]).toEqual(requests[0])
}, 10000)

it('manages the reference catalog in the system workspace and switches document direction', async () => {
  const setPath = '/api/v1/reference-code-sets/'
  const writes: Array<{ path: string; method: string | undefined; body: unknown }> = []
  let sets: Array<{ uuid: string; name: string; version: string }> = []
  let codes: Array<{ uuid: string; code: string; display_name: string; active: boolean }> = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['System Administrator'] })
    if (init?.method === 'POST' || init?.method === 'PATCH') {
      expect(new Headers(init.headers).get('Idempotency-Key')).toBeTruthy()
      const body = JSON.parse(String(init.body))
      writes.push({ path: String(url), method: init.method, body })
      if (url === setPath) {
        sets = [{ uuid: 'set-id', ...body }]
        return Response.json(sets[0], { status: 201 })
      }
      if (url === setPath + 'set-id/') {
        sets = [{ ...sets[0], ...body }]
        return Response.json(sets[0])
      }
      if (url === setPath + 'set-id/codes/') {
        codes = [{ uuid: 'code-id', ...body }]
        return Response.json(codes[0], { status: 201 })
      }
      if (url === '/api/v1/reference-codes/code-id/') {
        codes = [{ ...codes[0], ...body }]
        return Response.json(codes[0])
      }
    }
    if (url === setPath) return Response.json(sets)
    if (url === setPath + 'set-id/codes/') return Response.json(codes)
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  const nav = await screen.findByRole('navigation')
  await user.click(within(nav).getByRole('link', { name: 'Reference code sets' }))
  await user.click(await screen.findByRole('button', { name: 'Add code set' }))
  await user.type(screen.getByLabelText('Set name'), 'Test set')
  await user.type(screen.getByLabelText('Version'), '1')
  await user.click(screen.getByRole('button', { name: 'Save' }))
  const setsTable = await screen.findByRole('table', { name: 'Reference code sets' })
  await user.click(within(setsTable).getByRole('button', { name: 'Edit' }))
  await user.clear(screen.getByLabelText('Version'))
  await user.type(screen.getByLabelText('Version'), '2')
  await user.click(screen.getByRole('button', { name: 'Save' }))
  await user.click(await screen.findByRole('button', { name: 'View codes' }))
  await user.click(await screen.findByRole('button', { name: 'Add code' }))
  await user.type(screen.getByLabelText('Code'), 'T01')
  await user.type(screen.getByLabelText('Display name'), 'Test label')
  await user.click(screen.getByRole('button', { name: 'Save' }))
  const table = await screen.findByRole('table', { name: 'Reference codes' })
  await user.click(within(table).getByRole('button', { name: 'Edit' }))
  await user.click(screen.getByLabelText('Active'))
  await user.click(screen.getByRole('button', { name: 'Save' }))
  await screen.findByText('Inactive')
  expect(writes).toEqual([
    { path: setPath, method: 'POST', body: { name: 'Test set', version: '1' } },
    { path: setPath + 'set-id/', method: 'PATCH', body: { name: 'Test set', version: '2' } },
    { path: setPath + 'set-id/codes/', method: 'POST', body: { code: 'T01', display_name: 'Test label', active: true } },
    { path: '/api/v1/reference-codes/code-id/', method: 'PATCH', body: { code: 'T01', display_name: 'Test label', active: false } },
  ])
  expect(document.documentElement.dir).toBe('ltr')
  await user.click(screen.getByRole('button', { name: 'العربية' }))
  expect(document.documentElement.dir).toBe('rtl')
  expect(await screen.findByRole('heading', { name: 'مجموعات الرموز المرجعية' })).toBeTruthy()
})

it('records allergies and chronic conditions and submits a versioned correction', async () => {
  const patient = 'ac7b8282-a25b-4c30-8f02-d94cfa975f26'
  const record = '590d3830-4b13-42cb-bb37-8b2f80ebef45'
  const base = `/api/v1/patients/${patient}/`
  const entryPath = `/api/v1/clinical-entries/${record}/`
  const content = {
    clinical_date: '2026-11-18', substance: 'Test allergen',
    reaction: 'Test reaction', severity: 'Mild', allergy_status: 'Active',
  }
  const entry = { public_uuid: record, entry_type: 'allergy', clinical_date: content.clinical_date,
    status: 'signed', content, facility_name: 'Test clinic', clinician_name: 'Test doctor' }
  const writes: Array<{ path: string; body: unknown }> = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Doctor'] })
    if (url === '/api/v1/patients/search/') return Response.json([{ public_uuid: patient, full_name: 'Test patient' }])
    if (url === base) return Response.json({ public_uuid: patient, full_name: 'Test patient' })
    if (url === base + 'timeline/') return Response.json({ entries: [entry] })
    if (url === entryPath) return Response.json(entry)
    if (url === entryPath + 'versions/') return Response.json([{ version_number: 1, status: 'signed', snapshot: content }])
    if (init?.method === 'POST' && [base + 'allergies/', base + 'chronic-conditions/', entryPath + 'corrections/'].includes(String(url))) {
      writes.push({ path: String(url), body: JSON.parse(String(init.body)) })
      expect(new Headers(init.headers).get('Idempotency-Key')).toBeTruthy()
      return Response.json({}, { status: 201 })
    }
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await user.type(await screen.findByLabelText('Full name'), 'Test patient')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  await user.click(await screen.findByRole('link', { name: 'View details' }))
  await user.click(await screen.findByRole('button', { name: 'Allergies, conditions and results' }))
  await user.click(screen.getByRole('button', { name: 'Add record' }))
  fireEvent.change(screen.getByLabelText('Clinical date'), { target: { value: content.clinical_date } })
  await user.type(screen.getByLabelText('Allergen'), content.substance)
  await user.type(screen.getByLabelText('Reaction'), content.reaction)
  await user.type(screen.getByLabelText('Severity'), content.severity)
  await user.type(screen.getByLabelText('Status'), content.allergy_status)
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Save' }))
  await user.click(await screen.findByRole('button', { name: 'View record details' }))
  await user.click(await screen.findByRole('button', { name: 'Prepare correction' }))
  await user.type(await screen.findByLabelText('Correction reason'), 'Clarify reaction')
  await user.clear(screen.getByLabelText('Reaction'))
  await user.type(screen.getByLabelText('Reaction'), 'Updated reaction')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Save' }))
  await screen.findByText('Correction saved as an unsigned version.')
  await user.selectOptions(screen.getByLabelText('Entry type'), 'chronic_condition')
  await user.click(screen.getByRole('button', { name: 'Add record' }))
  fireEvent.change(screen.getByLabelText('Onset date'), { target: { value: '2026-11-19' } })
  await user.type(screen.getByLabelText('Condition name'), 'Test condition')
  await user.type(screen.getByLabelText('Status'), 'Active')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Save' }))
  expect(writes).toEqual([
    { path: base + 'allergies/', body: content },
    { path: entryPath + 'corrections/', body: {
      base_version_number: 1, correction_reason: 'Clarify reaction', content: { ...content, reaction: 'Updated reaction' },
    } },
    { path: base + 'chronic-conditions/', body: { onset_date: '2026-11-19', condition_name: 'Test condition', condition_status: 'Active' } },
  ])
}, 10000)

it('signs the reviewed encounter version and preserves the earlier signed snapshot after correction', async () => {
  const patient = 'ac7b8282-a25b-4c30-8f02-d94cfa975f26'
  const entryUuid = '590d3830-4b13-42cb-bb37-8b2f80ebef45'
  const patientPath = `/api/v1/patients/${patient}/`
  const entryPath = `/api/v1/clinical-entries/${entryUuid}/`
  const original = {
    encounter_date: '2026-11-18', complaint: 'Test complaint', treatment_plan: 'Original plan',
    vitals: [{ type: 'Temperature', value: 37, unit: 'C', code_uuids: ['fixture-code'] }],
    diagnoses: [{ description: 'Test diagnosis', diagnosis_status: 'active' }],
    history: [{ history_type: 'family', description: 'Test family history' }],
    procedures: [{ procedure_name: 'Test procedure', procedure_date: '2026-11-18', description: 'Test notes' }],
  }
  const versions = [{ version_number: 1, status: 'unsigned', snapshot: original }]
  let published = versions[0]
  const signRequests: Array<{ version: number; key: string | null }> = []
  let correctionRequest: unknown
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Doctor'] })
    if (url === '/api/v1/patients/search/') return Response.json([{ public_uuid: patient, full_name: 'Test patient' }])
    if (url === patientPath) return Response.json({ public_uuid: patient, full_name: 'Test patient' })
    const entry = () => ({ public_uuid: entryUuid, entry_type: 'encounter', clinical_date: original.encounter_date,
      facility_name: 'Test clinic', clinician_name: 'Test doctor', status: published.status, content: published.snapshot })
    if (url === patientPath + 'timeline/') return Response.json({ entries: [entry()] })
    if (url === entryPath) return Response.json(entry())
    if (url === entryPath + 'versions/') return Response.json(versions)
    if (url === entryPath + 'sign/' && init?.method === 'POST') {
      const { version_number } = JSON.parse(String(init.body))
      signRequests.push({ version: version_number, key: new Headers(init.headers).get('Idempotency-Key') })
      published = versions[version_number - 1]
      published.status = 'signed'
      return Response.json(entry())
    }
    if (url === entryPath + 'corrections/' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body))
      correctionRequest = body
      const version = { version_number: 2, status: 'unsigned', snapshot: body.content }
      versions.push(version)
      return Response.json(version, { status: 201 })
    }
    return new Response(null, { status: 404 })
  })

  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await user.type(await screen.findByLabelText('Full name'), 'Test patient')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  await user.click(await screen.findByRole('link', { name: 'View details' }))
  await user.click(await screen.findByRole('button', { name: 'Allergies, conditions and results' }))
  await user.selectOptions(screen.getByLabelText('Entry type'), 'encounter')
  await user.click(await screen.findByRole('button', { name: 'View record details' }))
  await user.click(await screen.findByRole('button', { name: 'Version history' }))
  expect(await screen.findByRole('heading', { name: 'Version 1' })).toBeTruthy()
  await user.click(screen.getByRole('button', { name: 'Sign version' }))
  await screen.findByText('Version signed.')

  await user.click(await screen.findByRole('button', { name: 'Prepare correction' }))
  await user.clear(await screen.findByLabelText('Treatment plan'))
  await user.type(screen.getByLabelText('Treatment plan'), 'Revised plan')
  await user.type(screen.getByLabelText('Correction reason'), 'Update plan')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Save' }))
  await screen.findByText('Correction saved as an unsigned version.')
  expect(correctionRequest).toEqual({ base_version_number: 1, correction_reason: 'Update plan',
    content: { ...original, treatment_plan: 'Revised plan' } })
  expect(published.snapshot.treatment_plan).toBe('Original plan')

  await user.click(await screen.findByRole('button', { name: 'View record details' }))
  await user.click(await screen.findByRole('button', { name: 'Version history' }))
  expect(await screen.findByRole('heading', { name: 'Version 2' })).toBeTruthy()
  await user.click(screen.getByRole('button', { name: 'Sign version' }))
  await screen.findByText('Version signed.')
  const history = within(await screen.findByRole('table', { name: 'Version history' }))
  await user.click(within(history.getByRole('row', { name: /^1 Signed/ })).getByRole('button', { name: 'Review version' }))
  expect(await screen.findByRole('heading', { name: 'Version 1' })).toBeTruthy()
  expect(screen.getByText('Original plan')).toBeTruthy()
  expect(screen.getByText('Revised plan')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Sign version' })).toBeNull()
  expect(signRequests.map(({ version }) => version)).toEqual([1, 2])
  expect(signRequests.every(({ key }) => Boolean(key))).toBe(true)
  expect(signRequests[0].key).not.toBe(signRequests[1].key)
}, 15000)

it('loads the patient summary and prioritizes allergies and chronic conditions', async () => {
  const patient = 'ac7b8282-a25b-4c30-8f02-d94cfa975f26'
  const path = `/api/v1/patients/${patient}/`
  const entry = { clinical_date: '2026-11-18', facility_name: 'Test clinic', clinician_name: 'Test doctor', status: 'signed' }
  const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Doctor'] })
    if (url === '/api/v1/patients/search/') return Response.json([{ public_uuid: patient, full_name: 'Test patient' }])
    if (url === path) return Response.json({ public_uuid: patient, full_name: 'Test patient' })
    if (url === path + 'summary/') {
      expect(init?.method).toBe('GET')
      expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer active')
      return Response.json({
        patient_uuid: patient,
        allergies: [{ ...entry, entry_type: 'allergy', content: { substance: 'Test allergen', severity: 'Mild' } }],
        chronic_conditions: [{ ...entry, entry_type: 'chronic_condition', content: { condition_name: 'Test condition' } }],
        recent_diagnoses: [{ ...entry, entry_type: 'diagnosis', content: { description: 'Test diagnosis' } }],
        vitals: [{ ...entry, entry_type: 'vital_sign', content: { type: 'Temperature', value: 37.2, unit: 'C' } }],
        history: [], procedures: [],
        care_plans: [{ ...entry, entry_type: 'encounter', content: { treatment_plan: 'Test care plan' } }],
      })
    }
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await user.type(await screen.findByLabelText('Full name'), 'Test patient')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  await user.click(await screen.findByRole('link', { name: 'View details' }))
  const open = await screen.findByRole('button', { name: 'Unified medical summary' })
  expect(fetcher.mock.calls.some(([url]) => url === path + 'summary/')).toBe(false)
  await user.click(open)
  expect((await screen.findByText('Test allergen')).closest('details')?.open).toBe(true)
  expect(screen.getByText('Test condition').closest('details')?.open).toBe(true)
  const panel = screen.getByRole('heading', { name: 'Unified medical summary' }).parentElement!
  expect(Array.from(panel.querySelectorAll('summary'), node => node.textContent)).toEqual([
    'Allergies', 'Chronic conditions', 'Recent diagnoses', 'Medical history', 'Vital signs', 'Medical procedures', 'Care plans',
  ])
  await user.click(screen.getByText('Vital signs'))
  expect(screen.getByText('37.2').closest('details')?.open).toBe(true)
  await user.click(screen.getByText('Care plans'))
  expect(screen.getByText('Test care plan').closest('details')?.open).toBe(true)
}, 10000)

it.each([
  { kind: 'laboratory_result', endpoint: 'lab-results', label: 'Lab test name', field: 'test_name' },
  { kind: 'imaging_result', endpoint: 'imaging-results', label: 'Imaging type', field: 'imaging_type' },
])('uploads an attachment-only $kind securely and reuses the retry key', async ({ kind, endpoint, label, field }) => {
  const patient = 'ac7b8282-a25b-4c30-8f02-d94cfa975f26'
  const base = `/api/v1/patients/${patient}/`
  const encounter = '91cee4d9-08ac-4092-afea-e5ca663d8f78'
  const uploads: Array<{ key: string | null; body: FormData }> = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: ['Doctor'] })
    if (url === '/api/v1/patients/search/') return Response.json([{ public_uuid: patient, full_name: 'Test patient' }])
    if (url === base) return Response.json({ public_uuid: patient, full_name: 'Test patient' })
    if (url === base + 'timeline/?type=encounter') return Response.json({ entries: [
      { public_uuid: encounter, clinical_date: '2026-11-17', content: { complaint: 'Test encounter' } },
    ] })
    if (url === base + 'timeline/') return Response.json({
      entries: [{ entry_type: kind, clinical_date: '2026-11-18', facility_name: 'Test clinic' }],
    })
    if (url === base + endpoint + '/') {
      const headers = new Headers(init?.headers)
      expect(headers.get('Authorization')).toBe('Bearer active')
      expect(headers.has('Content-Type')).toBe(false)
      uploads.push({ key: headers.get('Idempotency-Key'), body: init?.body as FormData })
      return uploads.length === 1 ? Response.json({ error: { code: 'AUDIT_PENDING' } }, { status: 503 }) : Response.json({}, { status: 201 })
    }
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await user.type(await screen.findByLabelText('Full name'), 'Test patient')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  await user.click(await screen.findByRole('link', { name: 'View details' }))
  await user.click(await screen.findByRole('button', { name: 'Allergies, conditions and results' }))
  await user.selectOptions(screen.getByLabelText('Entry type'), kind)
  expect(await screen.findByText('Details unavailable')).toBeTruthy()
  await user.click(screen.getByRole('button', { name: 'Add record' }))
  fireEvent.change(screen.getByLabelText('Examination date'), { target: { value: '2026-11-18' } })
  await user.type(screen.getByLabelText(label), 'Test exam')
  const dialog = within(screen.getByRole('dialog'))
  await dialog.findByRole('option', { name: /Test encounter/ })
  await user.selectOptions(dialog.getByLabelText('Linked encounter'), encounter)
  await user.click(dialog.getByRole('button', { name: 'Save' }))
  expect(uploads).toHaveLength(0)
  const file = new File(['%PDF-test'], 'test.pdf', { type: 'application/pdf' })
  await user.upload(screen.getByLabelText('Medical attachment'), file)
  await user.click(dialog.getByRole('button', { name: 'Save' }))
  await screen.findByText('The save is pending. Retry the same submission.')
  await user.click(dialog.getByRole('button', { name: 'Save' }))
  await screen.findByText('Saved.')
  expect(uploads).toHaveLength(2)
  expect(uploads[0].key).toBeTruthy()
  expect(uploads[1].key).toBe(uploads[0].key)
  expect(JSON.parse(String(uploads[1].body.get('data')))).toEqual({ exam_date: '2026-11-18', [field]: 'Test exam', encounter_uuid: encounter })
  expect(uploads[1].body.get('file')).toBe(file)
}, 10000)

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

it.each([
  { role: 'System Administrator', workspace: 'System administrator', heading: 'Tenant Administrators', create: 'Create tenant administrator', allowed: ['Tenant administrator'] },
  { role: 'Tenant Administrator', workspace: 'Tenant administrator', heading: 'Staff accounts', create: 'Create staff account', allowed: ['Doctor', 'Pharmacist', 'Insurance reader'] },
])('offers the account controls allowed in the $workspace workspace', async ({ role, workspace, heading, create, allowed }) => {
  const system = role === 'System Administrator'
  const tenantUuid = '10000000-0000-4000-8000-000000000101'
  const primary = { public_uuid: '10000000-0000-4000-8000-000000000102', email: 'listed@example.invalid',
    tenant_uuid: tenantUuid, patient_uuid: null, full_name: 'Listed account', status: 'Active' }
  const patient = { ...primary, public_uuid: '10000000-0000-4000-8000-000000000103',
    patient_uuid: '10000000-0000-4000-8000-000000000104', email: 'patient@example.invalid', full_name: 'Linked patient' }
  const catalog = ['Doctor', 'Pharmacist', 'Insurance Reader', 'Tenant Administrator', 'System Administrator', 'Patient']
    .map((name, index) => ({ name, role_id: index + 1 }))
  const writes: unknown[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/v1/auth/login/') return Response.json({ token: 'active', mfa_required: false })
    if (url === '/api/v1/auth/me/') return Response.json({ roles: [role] })
    if (url === '/api/v1/roles/') return Response.json(catalog)
    if (url === '/api/v1/tenants/') return Response.json([{ public_uuid: tenantUuid, name: 'Test facility' }])
    if (url === '/api/v1/users/' && init?.method === 'POST') {
      writes.push(JSON.parse(String(init.body)))
      return Response.json(primary, { status: 201 })
    }
    if (url === '/api/v1/users/' + patient.public_uuid + '/') {
      return Response.json({ error: { code: 'NOT_FOUND' } }, { status: 404 })
    }
    if (url === '/api/v1/users/') {
      const accounts = system ? [primary, patient, { ...primary, tenant_uuid: null,
        public_uuid: '10000000-0000-4000-8000-000000000105', full_name: 'Global administrator' }] : [primary, patient]
      return Response.json(accounts)
    }
    return new Response(null, { status: 404 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter><SessionProvider><App /></SessionProvider></MemoryRouter>)
  await submitLogin(user)
  await screen.findByRole('heading', { name: workspace })
  const navigation = within(screen.getByRole('navigation', { name: 'Workspace navigation' }))
  expect(navigation.queryByRole('link', { name: system ? 'Staff accounts' : 'Tenant Administrators' })).toBeNull()
  await user.click(navigation.getByRole('link', { name: heading }))
  const table = await screen.findByRole('table', { name: heading })
  expect(within(table).queryByText('Global administrator')).toBeNull()
  expect(within(table).queryByText('Linked patient')).toBeNull()
  await user.click(screen.getByRole('button', { name: create }))
  const dialog = within(screen.getByRole('dialog', { name: create }))
  const roles = await dialog.findByRole('group', { name: 'Roles' })
  if (system) {
    expect(await within(roles).findByText(allowed[0])).toBeTruthy()
    expect(within(roles).queryByRole('checkbox')).toBeNull()
    expect((dialog.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)
    await user.selectOptions(await dialog.findByLabelText('Facility name'), tenantUuid)
  } else {
    expect((await within(roles).findAllByRole('checkbox')).map(input => input.parentElement?.textContent)).toEqual(allowed)
    await user.click(within(roles).getByRole('checkbox', { name: 'Doctor' }))
  }
  await user.type(dialog.getByLabelText('Email'), 'new@example.invalid')
  await user.type(dialog.getByLabelText('Initial password'), 'test-only')
  await user.click(dialog.getByRole('button', { name: 'Save' }))
  expect(await screen.findByText('Saved.')).toBeTruthy()
  expect(writes).toEqual([{ full_name: null, email: 'new@example.invalid', password: 'test-only',
    role_ids: system ? [4] : [1], ...(system ? { tenant_uuid: tenantUuid } : {}) }])
  await user.click(screen.getByRole('button', { name: 'Patient accounts' }))
  const row = await screen.findByRole('row', { name: /Linked patient/ })
  await user.click(within(row).getByRole('button', { name: 'Deactivate' }))
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Deactivate' }))
  expect(await screen.findByText('No accessible record was found.')).toBeTruthy()
})
