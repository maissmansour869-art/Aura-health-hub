import { describe, expect, it } from 'vitest'
import { ApiError } from '../../shared/api/client'
import { cleanSearch, duplicatePatients, registrationAttempt } from './contracts'

describe('patient request contracts', () => {
  const body = { full_name: 'Test only', gender: 'female', date_of_birth: '1997-03-20', phone: '201-555-0110', identifiers: [] }

  it('keeps the original retry key for the same payload and creates a key for new data', () => {
    const original = registrationAttempt(body)
    expect(registrationAttempt({ ...body }, original)).toBe(original)
    expect(registrationAttempt({ ...body, gender: 'other' }, original).key).not.toBe(original.key)
  })

  it('omits empty and unapproved search inputs', () => {
    const form = new FormData()
    form.set('full_name', ' Test only ')
    form.set('id_type', 'passport')
    form.set('id_value', ' 42 ')
    form.set('phone', ' ')
    form.set('tenant_id', '123')
    expect(cleanSearch(form)).toEqual({ full_name: 'Test only', id_type: 'passport', id_value: '42' })
  })

  it('distinguishes duplicate candidates from field validation errors', () => {
    const candidate = { ...body, public_uuid: 'synthetic-id' }
    expect(duplicatePatients(new ApiError(409, 'DUPLICATE_PATIENT', [candidate, null]))).toEqual([candidate])
    expect(duplicatePatients(new ApiError(422, 'VALIDATION_FAILED', [candidate]))).toEqual([])
  })
})
