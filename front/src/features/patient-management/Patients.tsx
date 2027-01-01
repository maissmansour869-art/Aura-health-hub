import { useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router'
import { Fingerprint, Plus, Search } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { ApiError, isPublicUuid } from '../../shared/api/client'
import { useAction } from '../../shared/api/useAction'
import { useResource } from '../../shared/api/useResource'
import { Button, DateTime, ErrorNotice, Field, Loading, Notice, PageHeading, Panel, Table } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'
import { EntrySources } from '../clinical-record/EntrySources'
import { EncounterForm } from '../clinical-record/EncounterForm'
import { ClinicalRecords } from '../clinical-record/ClinicalRecords'
import { MedicalSummary } from '../clinical-record/MedicalSummary'
import { cleanSearch, duplicatePatients, registrationAttempt } from './contracts'
import type { Patient, Registration } from './contracts'
import styles from './Patients.module.css'

const criteriaFields = [
  ['full_name', 'name', 'text'], ['date_of_birth', 'birth', 'date'],
  ['phone', 'phone', 'tel'], ['public_uuid', 'uuid', 'text'],
] as const
type Criterion = typeof criteriaFields[number][0] | 'identifier'

// Render the identifier type and value as a paired input.
function IdentifierFields({ prefix, required = false }: { prefix: string; required?: boolean }) {
  const { t } = useTranslation()
  return <div className="form-grid">
    <Field id={prefix + '-type'} label={t('identifierType')}>
      <select id={prefix + '-type'} name="id_type" required={required} defaultValue={required ? 'national_id' : ''}>
        {!required && <option value="">{t('select')}</option>}
        <option value="national_id">{t('nationalId')}</option><option value="passport">{t('passport')}</option>
      </select>
    </Field>
    <Field id={prefix + '-value'} label={t('identifierValue')}>
      <input id={prefix + '-value'} name="id_value" autoComplete="off" dir="ltr" required={required} />
    </Field>
  </div>
}

// Present patient matches with links to their public UUIDs.
function PatientRows({ patients, useExisting = false }: { patients: Patient[]; useExisting?: boolean }) {
  const { t } = useTranslation()
  return <Table label={t('results')} headings={[t('name'), t('birth'), t('phone'), t('actions')]} rows={patients.map(person => [
    <bdi>{person.full_name}</bdi>, <DateTime value={person.date_of_birth} dateOnly />, <bdi>{person.phone}</bdi>,
    isPublicUuid(person.public_uuid) ? <Link className="button button-secondary" to={'/workspace/doctor/patients/' + person.public_uuid}>
      {t(useExisting ? 'duplicateUseExisting' : 'view')}</Link> : null,
  ])} />
}

// Collect patient search criteria and render server-returned matches.
export function PatientSearch({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const operation = useAction()
  const [method, setMethod] = useState<Criterion>('full_name')
  const [advanced, setAdvanced] = useState(false)
  const [warning, setWarning] = useState('')
  const [patients, setPatients] = useState<Patient[]>()
  const prefix = embedded ? 'dashboard-search' : 'patient-search'

  // Validate the criteria and send them in the POST body.
  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const criteria = cleanSearch(new FormData(event.currentTarget))
    if (!Object.keys(criteria).length) { setWarning('chooseCriterion'); return }
    if (!!criteria.id_type !== !!criteria.id_value) { setWarning('identifierPair'); return }
    if (criteria.public_uuid && !isPublicUuid(criteria.public_uuid)) { setWarning('invalidUuid'); return }
    setWarning('')
    setPatients(undefined)
    void operation.run(async () => setPatients(await request<Patient[]>('patients/search/', { method: 'POST', body: criteria })))
  }

  return <div className="stack">
    {!embedded && <PageHeading title={t('search')} description={t('searchHelp')} />}
    <Panel title={embedded ? t('search') : undefined} description={embedded ? t('searchHelp') : undefined}>
      <form className="stack" onSubmit={search} aria-busy={operation.busy}>
        <div className={styles.searchInputs}>
          <Field id={prefix + '-mode'} label={t('criteria')}>
            <select id={prefix + '-mode'} disabled={operation.busy} value={advanced ? 'advanced' : method} onChange={event => {
              const next = event.target.value
              setAdvanced(next === 'advanced')
              if (next !== 'advanced') setMethod(next as Criterion)
              setWarning('')
              setPatients(undefined)
            }}>
              {criteriaFields.map(([key, label]) => <option value={key} key={key}>{t(label)}</option>)}
              <option value="identifier">{t('identifier')}</option><option value="advanced">{t('advanced')}</option>
            </select>
          </Field>
          <div className={advanced ? 'form-grid' : 'stack'}>
            {criteriaFields.filter(([key]) => advanced || key === method).map(([key, label, type]) =>
              <Field key={key} id={prefix + '-' + key} label={t(label)}>
                <input id={prefix + '-' + key} type={type} name={key} autoComplete="off" dir={key === 'full_name' ? 'auto' : 'ltr'} />
              </Field>)}
            {(advanced || method === 'identifier') && <div className={advanced ? styles.full : undefined}><IdentifierFields prefix={prefix} /></div>}
          </div>
          <Button type="submit" disabled={operation.busy}><Search size={18} aria-hidden="true" />{t(operation.busy ? 'working' : 'runSearch')}</Button>
        </div>
        {warning && <Notice kind="error">{t(warning)}</Notice>}
        <ErrorNotice error={operation.error} />
      </form>
    </Panel>
    {patients && <Panel title={t('results')}>
      {patients.length ? <PatientRows patients={patients} /> : <>
        <p className="empty" role="status">{t('emptySearch')}</p>
        <div className={styles.resultsActions}>
          <Link className="button button-secondary" to="/workspace/doctor/register" state={{ searched: true }}>
            <Plus size={18} aria-hidden="true" />{t('register')}
          </Link>
        </div>
      </>}
    </Panel>}
  </div>
}

// Display registration after search and handle replayable submissions.
export function RegisterPatient() {
  const { t } = useTranslation()
  const { request } = useSession()
  const navigate = useNavigate()
  const location = useLocation()
  const [identifiers, setIdentifiers] = useState<number[]>([])
  const [edited, setEdited] = useState(false)
  const nextId = useRef(0)
  const attempt = useRef<{ body: Registration; key: string; reviewToken?: string } | undefined>(undefined)
  const operation = useAction()
  const error = edited ? undefined : operation.error
  const matches = duplicatePatients(error)
  const reviewToken = error instanceof ApiError && error.code === 'DUPLICATE_PATIENT' ? error.duplicateReviewToken : undefined
  const retryable = Boolean(operation.error) && (!(operation.error instanceof ApiError) || operation.error.status >= 500)

  // Build a registration request from the approved demographic fields.
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const types = data.getAll('id_type')
    const values = data.getAll('id_value')
    const body = {
      full_name: String(data.get('full_name')).trim(),
      date_of_birth: String(data.get('date_of_birth')),
      gender: String(data.get('gender')),
      phone: String(data.get('phone')).trim(),
      identifiers: types.map((type, index) => ({ id_type: String(type), id_value: String(values[index]).trim() })),
    }
    send(registrationAttempt(body, attempt.current))
  }

  // Send the original registration and record any confirmation for a safe retry.
  function send({ body, key }: { body: Registration; key: string }, token?: string) {
    void operation.run(async () => {
      setEdited(false)
      attempt.current = { body, key, reviewToken: token }
      const patient = await request<Pick<Patient, 'public_uuid'>>('patients/', {
        method: 'POST', body, idempotencyKey: key, duplicateReviewToken: token,
      })
      if (isPublicUuid(patient.public_uuid)) navigate('/workspace/doctor/patients/' + patient.public_uuid, { replace: true })
    })
  }

  if (!location.state?.searched) return <div className="stack">
    <PageHeading title={t('register')} />
    <Panel><div className="stack"><Notice>{t('searchFirst')}</Notice>
      <div><Link className="button button-primary" to="/workspace/doctor/search">{t('search')}</Link></div>
    </div></Panel>
  </div>

  return <div className="stack">
    <PageHeading title={t('register')} description={t('registerHelp')} />
    <Panel><form className="stack" onSubmit={submit} onChange={() => setEdited(true)} aria-busy={operation.busy}>
      <fieldset disabled={operation.busy || retryable} className={styles.formFields}>
        <div className="form-grid">
          <Field id="register-name" label={t('name')}><input id="register-name" name="full_name" required dir="auto" /></Field>
          <Field id="register-dob" label={t('birth')}><input id="register-dob" name="date_of_birth" type="date" required dir="ltr" /></Field>
          <Field id="register-gender" label={t('gender')}><select id="register-gender" name="gender" defaultValue="" required>
            <option value="" disabled>{t('select')}</option>
            {['female', 'male', 'other', 'unspecified'].map(value => <option key={value} value={value}>{t(value)}</option>)}
          </select></Field>
          <Field id="register-phone" label={t('phone')}><input id="register-phone" name="phone" type="tel" required dir="ltr" /></Field>
        </div>
        {identifiers.map(id => <fieldset key={id}><legend>{t('identifier')}</legend>
          <IdentifierFields prefix={'register-id-' + id} required />
          <Button variant="ghost" onClick={() => { setEdited(true); setIdentifiers(items => items.filter(item => item !== id)) }}>{t('removeIdentifier')}</Button>
        </fieldset>)}
        <div className="actions"><Button variant="secondary" onClick={() => { setEdited(true); setIdentifiers(items => [...items, nextId.current++]) }}>
          <Fingerprint size={17} aria-hidden="true" />{t('addIdentifier')}</Button>
          <Button type="submit">{t(operation.busy ? 'working' : 'register')}</Button></div>
      </fieldset>
      <ErrorNotice error={error} />
      {matches.length > 0 && <section className="stack">
        <p>{t(reviewToken ? 'duplicateHelp' : 'duplicateBlockedHelp')}</p>
        <PatientRows patients={matches} useExisting />
        {reviewToken && <div>
          <Button variant="secondary" disabled={operation.busy} onClick={() => {
            if (attempt.current) send(attempt.current, reviewToken)
          }}>{t('duplicateConfirmDifferent')}</Button>
        </div>}
      </section>}
      {retryable && <div className="stack"><Notice>{t('registryRetry')}</Notice>
        <div><Button disabled={operation.busy} onClick={() => {
          if (attempt.current) send(attempt.current, attempt.current.reviewToken)
        }}>{t('retry')}</Button></div>
      </div>}
    </form></Panel>
  </div>
}

// Load basic patient details and offer identifier management to doctors.
function Details({ uuid, doctor = false }: { uuid: string; doctor?: boolean }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const resource = useResource<Patient>(request, isPublicUuid(uuid) ? 'patients/' + uuid + '/' : null)
  const action = useAction()
  const [saved, setSaved] = useState(false)
  const [clinicalRevision, setClinicalRevision] = useState(0)
  const data = resource.data
  const refreshClinical = () => setClinicalRevision(current => current + 1)

  // Add an identifier to the currently displayed patient.
  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    setSaved(false)
    void action.run(async () => {
      await request('patients/' + uuid + '/identifiers/', { method: 'POST', body: {
        id_type: String(fields.get('id_type')), id_value: String(fields.get('id_value')).trim(),
      } })
      form.reset()
      setSaved(true)
    })
  }

  if (!isPublicUuid(uuid)) return <Notice kind="error">{t('invalidUuid')}</Notice>
  return <div className="stack">
    {resource.loading && <Loading />}
    <ErrorNotice error={resource.error} />
    {resource.error != null && <div><Button variant="secondary" onClick={resource.refresh}>{t('retry')}</Button></div>}
    {data && <>
      <Panel title={data.full_name}>
        <dl className="detail-list">
          <dt>{t('uuid')}</dt><dd><bdi>{data.public_uuid}</bdi></dd>
          <dt>{t('birth')}</dt><dd><DateTime value={data.date_of_birth} dateOnly /></dd>
          <dt>{t('gender')}</dt><dd><bdi>{t(data.gender, { defaultValue: data.gender })}</bdi></dd>
          <dt>{t('phone')}</dt><dd><bdi>{data.phone}</bdi></dd>
        </dl>
      </Panel>
      {doctor && <Panel title={t('addIdentifier')}>
        <form className="stack" onSubmit={add}><IdentifierFields prefix="detail-id" required />
          <ErrorNotice error={action.error} />{saved && <Notice kind="success">{t('saved')}</Notice>}
          <div><Button type="submit" disabled={action.busy}>{t(action.busy ? 'working' : 'save')}</Button></div>
        </form>
      </Panel>}
      {doctor && <>
        <MedicalSummary uuid={uuid} refreshKey={clinicalRevision} />
        <EncounterForm uuid={uuid} onSaved={refreshClinical} />
        <ClinicalRecords uuid={uuid} refreshKey={clinicalRevision} onChanged={refreshClinical} />
        <EntrySources uuid={uuid} refreshKey={clinicalRevision} />
      </>}
    </>}
  </div>
}

// Render a doctor's patient details route from its public UUID.
export function PatientDetails() {
  const { t } = useTranslation()
  const { uuid = '' } = useParams()
  return <div className="stack"><PageHeading title={t('patientDetails')} actions={
    <Link className="button button-secondary" to="/workspace/doctor/search">{t('search')}</Link>
  } /><Details key={uuid} uuid={uuid} doctor /></div>
}

// Load the basic patient record linked to the active session identity.
export function MyPatientDetails() {
  const { t } = useTranslation()
  const { identity } = useSession()
  const uuid = identity.data?.patient_uuid
  return <div className="stack">
    <PageHeading title={t('myDetails')} description={t('myDetailsHelp')} />
    {uuid ? <Details key={uuid} uuid={uuid} /> : <Panel><Notice>{t('unlinkedPatient')}</Notice></Panel>}
  </div>
}
