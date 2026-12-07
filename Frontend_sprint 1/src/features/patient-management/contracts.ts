import { ApiError } from '../../shared/api/client'

export type Patient = { public_uuid: string; full_name: string; date_of_birth: string; gender: string; phone: string }
export type Identifier = { id_type: string; id_value: string }
export type SearchCriteria = Partial<Pick<Patient, 'public_uuid' | 'full_name' | 'date_of_birth' | 'phone'> & Identifier>
export type Registration = Omit<Patient, 'public_uuid'> & { identifiers: Identifier[] }

// Extract only approved, nonempty patient search fields.
export function cleanSearch(form: FormData): SearchCriteria {
  const keys = ['public_uuid', 'full_name', 'date_of_birth', 'phone', 'id_type', 'id_value'] as const
  const criteria: SearchCriteria = {}
  for (const key of keys) {
    const value = String(form.get(key) ?? '').trim()
    if (value) criteria[key] = value
  }
  return criteria
}

// Retain the same registration key when the submitted payload is unchanged.
export function registrationAttempt(body: Registration, previous?: { body: Registration; key: string }) {
  return previous && JSON.stringify(previous.body) === JSON.stringify(body)
    ? previous : { body, key: crypto.randomUUID() }
}

// Read patient candidates only from the documented duplicate error.
export function duplicatePatients(error: unknown): Patient[] {
  if (!(error instanceof ApiError) || error.code !== 'DUPLICATE_PATIENT') return []
  return error.details.filter((entry): entry is Patient =>
    !!entry && typeof entry === 'object' && typeof Reflect.get(entry, 'public_uuid') === 'string'
    && typeof Reflect.get(entry, 'full_name') === 'string'
    && typeof Reflect.get(entry, 'date_of_birth') === 'string',
  )
}
