import { useState } from 'react'
import type { FormEvent } from 'react'
import { useOutletContext } from 'react-router'
import { Plus, RefreshCw } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { Workspace } from '../../app/workspaces'
import { assignableRoles, useRoleCatalog } from '../access-control/useRoleCatalog'
import { isPublicUuid } from '../../shared/api/client'
import { useAction } from '../../shared/api/useAction'
import { useResource } from '../../shared/api/useResource'
import { Button, Dialog, ErrorNotice, Field, Loading, Notice, PageHeading, Panel, Status, Table } from '../../shared/ui'
import { useSession } from './session'

const facilityTypes = ['Hospital', 'Clinic', 'Pharmacy', 'Insurance'] as const
export type Facility = {
  public_uuid: string; name: string; tenant_type: typeof facilityTypes[number]; status: string
  session_timeout_min: number; max_failed_attempts: number
}
type Account = { public_uuid: string; tenant_uuid: string | null; patient_uuid: string | null; full_name: string | null; email: string; status: string }

// Render the facility session and lockout policy inputs.
function PolicyFields({ facility }: { facility?: Facility }) {
  const { t } = useTranslation()
  return <div className="form-grid">
    <Field id="facility-timeout" label={t('timeout')}><input id="facility-timeout" name="session_timeout_min" type="number" step={1} min={1} max={2147483647}
      defaultValue={facility?.session_timeout_min} required /></Field>
    <Field id="facility-attempts" label={t('attempts')}><input id="facility-attempts" name="max_failed_attempts" type="number" step={1} min={1} max={2147483647}
      defaultValue={facility?.max_failed_attempts} required /></Field>
  </div>
}

type FacilityUpdate = { kind: 'edit' | 'Suspended' | 'Archived'; facility: Facility }
type FacilityDialogState = { kind: 'new' } | FacilityUpdate

// Collect the facility and its first administrator in one recoverable form.
function FacilityOnboardingDialog({ facility, onFacilityCreated, onClose, onCompleted }: {
  facility?: Facility; onFacilityCreated: (created: Facility) => void; onClose: () => void; onCompleted: () => void
}) {
  const { t } = useTranslation()
  const { request } = useSession()
  const catalog = useRoleCatalog(true)
  const firstAdminRole = catalog.data?.find(role => role.name === 'Tenant Administrator')
  const action = useAction()

  // Create the facility once and associate the first administrator with its returned UUID.
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!firstAdminRole) return
    const form = new FormData(event.currentTarget)
    void action.run(async () => {
      let tenant = facility
      if (!tenant) {
        tenant = await request<Facility>('tenants/', { method: 'POST', body: {
          name: String(form.get('name')).trim(),
          tenant_type: String(form.get('tenant_type')),
          session_timeout_min: Number(form.get('session_timeout_min')),
          max_failed_attempts: Number(form.get('max_failed_attempts')),
        } })
        onFacilityCreated(tenant)
      }
      await request<Account>('users/', { method: 'POST', body: {
        full_name: String(form.get('full_name')).trim() || null,
        email: String(form.get('email')).trim(),
        password: String(form.get('password')),
        tenant_uuid: tenant.public_uuid,
        role_ids: [firstAdminRole.role_id],
      } })
      onCompleted()
    })
  }

  return <Dialog title={t(facility ? 'resumeFacilitySetup' : 'newTenant')} onClose={() => { if (!action.busy) onClose() }}>
    <form className="stack" onSubmit={submit} aria-busy={action.busy}>
      {facility ? <Notice>{t('facilityAwaitingAdmin', { name: facility.name })}</Notice> : <>
        <Field id="facility-name" label={t('tenantName')}><input id="facility-name" name="name" dir="auto" required /></Field>
        <Field id="facility-type" label={t('tenantType')}>
          <select id="facility-type" name="tenant_type" defaultValue="" required><option value="" disabled>{t('select')}</option>
            {facilityTypes.map(type => <option key={type} value={type}>{t(type)}</option>)}</select>
        </Field>
        <PolicyFields />
      </>}
      <fieldset className="stack" disabled={action.busy}>
        <legend>{t('firstAdmin')}</legend>
        <StaffIdentityFields includePassword />
        <p className="muted">{t('activationNote')}</p>
      </fieldset>
      {catalog.loading && <Loading />}
      <ErrorNotice error={catalog.error} />
      {Boolean(catalog.error) && <div><Button variant="secondary" onClick={catalog.refresh}>{t('retry')}</Button></div>}
      {catalog.data && !firstAdminRole && <Notice kind="error">{t('facilityAdminRoleUnavailable')}</Notice>}
      <ErrorNotice error={action.error} />
      <div className="actions"><Button type="submit" disabled={action.busy || !firstAdminRole}>
        {t(action.busy ? 'working' : facility ? 'retryFirstAdmin' : 'save')}</Button></div>
    </form>
  </Dialog>
}

// Capture facility policy and confirmed lifecycle changes.
function FacilityDialog({ state, onClose, onSaved }: { state: FacilityUpdate; onClose: () => void; onSaved: () => void }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const action = useAction()
  const policy = state.kind === 'edit'
  const label = policy ? 'edit' : state.kind === 'Suspended' ? 'suspend' : 'archive'

  // Send the policy or lifecycle update to the existing facility endpoint.
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const body = policy ? {
      session_timeout_min: Number(form.get('session_timeout_min')),
      max_failed_attempts: Number(form.get('max_failed_attempts')),
    } : { status: state.kind }
    void action.run(async () => {
      await request<Facility>('tenants/' + state.facility.public_uuid + '/', { method: 'PATCH', body })
      onSaved()
    })
  }
  return <Dialog title={t(label)} onClose={() => { if (!action.busy) onClose() }}>
    <form className="stack" onSubmit={submit} aria-busy={action.busy}>
      <p><bdi>{state.facility.name}</bdi></p>
      {policy ? <PolicyFields facility={state.facility} /> : <Notice>{t('confirmTenant')}</Notice>}
      <ErrorNotice error={action.error} />
      <div className="actions"><Button type="submit" variant={policy ? 'primary' : 'danger'} disabled={action.busy}>
        {t(action.busy ? 'working' : policy ? 'save' : label)}</Button></div>
    </form>
  </Dialog>
}

// List facilities and offer the operations authorized by the facility API.
export function Facilities() {
  const { t } = useTranslation()
  const { request } = useSession()
  const resource = useResource<Facility[]>(request, 'tenants/')
  const [dialog, setDialog] = useState<FacilityDialogState>()
  const [saved, setSaved] = useState<'saved' | 'facilitySetupComplete'>()
  const [awaitingAdministrator, setAwaitingAdministrator] = useState<Facility>()
  // Open the selected facility action and clear prior confirmation.
  const open = (state: FacilityDialogState) => { setSaved(undefined); setDialog(state) }

  // Remember the created facility so retries can only submit the administrator.
  function rememberFacility(facility: Facility) {
    setAwaitingAdministrator(facility)
    resource.refresh()
  }

  // Publish completion only after both requests have succeeded.
  function completeSetup() {
    setAwaitingAdministrator(undefined)
    setDialog(undefined)
    setSaved('facilitySetupComplete')
    resource.refresh()
  }

  return <div className="stack">
    <PageHeading title={t('tenants')} description={t('tenantsHelp')} actions={<>
      <Button variant="secondary" disabled={resource.loading} onClick={resource.refresh}><RefreshCw size={17} aria-hidden="true" />{t('refresh')}</Button>
      {resource.data && !awaitingAdministrator && <Button onClick={() => open({ kind: 'new' })}><Plus size={17} aria-hidden="true" />{t('newTenant')}</Button>}
    </>} />
    {saved && <Notice kind="success">{t(saved)}</Notice>}
    {awaitingAdministrator && dialog?.kind !== 'new' && <Panel><div className="stack">
      <Notice>{t('facilityAwaitingAdmin', { name: awaitingAdministrator.name })}</Notice>
      <div><Button onClick={() => open({ kind: 'new' })}>{t('resumeFacilitySetup')}</Button></div>
    </div></Panel>}
    <Panel>
      {resource.loading && <Loading />}
      <ErrorNotice error={resource.error} />
      {resource.data && <Table label={t('tenants')} headings={[t('tenantName'), t('tenantType'), t('status'), t('timeout'), t('attempts'), t('actions')]} rows={resource.data.map(item => [
        <bdi>{item.name}</bdi>, t(item.tenant_type), <Status value={item.status} />, item.session_timeout_min, item.max_failed_attempts,
        <div className="actions">
          <Button variant="ghost" onClick={() => open({ kind: 'edit', facility: item })}>{t('edit')}</Button>
          {item.status === 'Active' && <Button variant="secondary" onClick={() => open({ kind: 'Suspended', facility: item })}>{t('suspend')}</Button>}
          {item.status !== 'Archived' && <Button variant="secondary" onClick={() => open({ kind: 'Archived', facility: item })}>{t('archive')}</Button>}
        </div>,
      ])} />}
    </Panel>
    {dialog?.kind === 'new' && <FacilityOnboardingDialog facility={awaitingAdministrator} onFacilityCreated={rememberFacility}
      onClose={() => setDialog(undefined)} onCompleted={completeSetup} />}
    {dialog && dialog.kind !== 'new' && <FacilityDialog state={dialog} onClose={() => setDialog(undefined)} onSaved={() => {
      setDialog(undefined); setSaved('saved'); resource.refresh()
    }} />}
  </div>
}

type AccountDialogState = { kind: 'new' } | { kind: 'edit' | 'deactivate'; account: Account }

// Render the common staff identity fields and the initial password for new accounts.
function StaffIdentityFields({ account, includePassword }: { account?: Account; includePassword: boolean }) {
  const { t } = useTranslation()
  return <>
    <Field id="staff-name" label={t('name')}><input id="staff-name" name="full_name" defaultValue={account?.full_name ?? ''} dir="auto" /></Field>
    <Field id="staff-email" label={t('email')}><input id="staff-email" name="email" type="email" required dir="ltr"
      maxLength={254} defaultValue={account?.email ?? ''} /></Field>
    {includePassword && <Field id="staff-password" label={t('initialPassword')}>
      <input id="staff-password" name="password" type="password" maxLength={4096} autoComplete="new-password" dir="ltr" required />
    </Field>}
  </>
}

// Create an account in the workspace scope or manage an existing account.
function AccountDialog({ state, system, onClose, onSaved }: {
  state: AccountDialogState; system: boolean; onClose: () => void; onSaved: () => void
}) {
  const { t } = useTranslation()
  const { request } = useSession()
  const action = useAction()
  const [facility, setFacility] = useState('')
  const [missingRole, setMissingRole] = useState(false)
  const create = state.kind === 'new'
  const deactivate = state.kind === 'deactivate'
  const catalog = useRoleCatalog(create)
  const facilities = useResource<Facility[]>(request, create && system ? 'tenants/' : null)
  const roles = assignableRoles(catalog.data ?? [], system)
  const administratorRole = system ? roles[0] : undefined
  const createLabel = system ? 'addTenantAdministrator' : 'addAccount'
  const label = create ? createLabel : deactivate ? 'deactivate' : 'edit'

  // Validate the role selection and send the documented account payload.
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const selectedRoles = form.getAll('role_ids')
    const roleIds = system && administratorRole
      ? [administratorRole.role_id]
      : roles.filter(role => selectedRoles.includes(String(role.role_id))).map(role => role.role_id)
    if (create && system && !facility) return
    if (create && !roleIds.length) { setMissingRole(true); return }
    setMissingRole(false)
    const body = deactivate ? { status: 'Inactive' } : {
      full_name: String(form.get('full_name')).trim() || null,
      email: String(form.get('email')).trim(),
      ...(create ? { password: String(form.get('password')), role_ids: roleIds, ...(facility ? { tenant_uuid: facility } : {}) } : {}),
    }
    void action.run(async () => {
      await request(create ? 'users/' : 'users/' + state.account.public_uuid + '/', { method: create ? 'POST' : 'PATCH', body })
      onSaved()
    })
  }
  return <Dialog title={t(label)} onClose={() => { if (!action.busy) onClose() }}>
    <form className="stack" onSubmit={submit} aria-busy={action.busy}>
      {deactivate ? <><bdi>{state.account.email}</bdi><Notice>{t('confirmAccount')}</Notice></> :
        <StaffIdentityFields account={create ? undefined : state.account} includePassword={create} />}
      {create && <>
        {system && <Field id="staff-facility" label={t('tenantName')}><select id="staff-facility" required value={facility} onChange={event => setFacility(event.target.value)}>
          <option value="" disabled>{t('select')}</option>
          {facilities.data?.map(item => <option key={item.public_uuid} value={item.public_uuid}>{item.name}</option>)}
        </select></Field>}
        {(catalog.loading || facilities.loading) && <Loading />}
        <ErrorNotice error={catalog.error} /><ErrorNotice error={facilities.error} />
        <fieldset><legend>{t('roles')}</legend>{system
          ? administratorRole && <p>{t(administratorRole.name)}</p>
          : roles.map(role => <label className="check" key={role.role_id}>
            <input type="checkbox" name="role_ids" value={role.role_id} />{t(role.name, { defaultValue: role.name })}
          </label>)}</fieldset>
        {system && catalog.data && !administratorRole && <Notice kind="error">{t('facilityAdminRoleUnavailable')}</Notice>}
        {missingRole && <Notice kind="error">{t('chooseRole')}</Notice>}
        <p className="muted">{t('activationNote')}</p>
      </>}
      <ErrorNotice error={action.error} />
      <div className="actions"><Button type="submit" variant={deactivate ? 'danger' : 'primary'}
        disabled={action.busy || (create && (!catalog.data || (system && (!facility || !administratorRole))))}>
        {t(action.busy ? 'working' : deactivate ? 'deactivate' : 'save')}</Button></div>
    </form>
  </Dialog>
}

// List the accounts returned for this administrator workspace.
export function Accounts() {
  const { t } = useTranslation()
  const { request } = useSession()
  const system = useOutletContext<Workspace>() === 'system'
  const title = system ? 'tenantAdministrators' : 'accounts'
  const description = system ? 'tenantAdministratorsHelp' : 'accountsHelp'
  const resource = useResource<Account[]>(request, 'users/')
  const [dialog, setDialog] = useState<AccountDialogState>()
  const [saved, setSaved] = useState(false)
  const [patientAccounts, setPatientAccounts] = useState(false)
  // Open the selected account action and clear prior confirmation.
  const open = (state: AccountDialogState) => { setSaved(false); setDialog(state) }

  const accounts = resource.data?.filter(account => patientAccounts
    ? Boolean(account.patient_uuid)
    : !account.patient_uuid && (!system || Boolean(account.tenant_uuid)))

  return <div className="stack">
    <PageHeading title={t(title)} description={t(description)} actions={<>
      <Button variant="secondary" disabled={resource.loading} onClick={resource.refresh}><RefreshCw size={17} aria-hidden="true" />{t('refresh')}</Button>
      {resource.data && !patientAccounts && <Button onClick={() => open({ kind: 'new' })}><Plus size={17} aria-hidden="true" />{t(system ? 'addTenantAdministrator' : 'addAccount')}</Button>}
    </>} />
    {saved && <Notice kind="success">{t('saved')}</Notice>}
    <Panel>
      <div className="actions" role="group" aria-label={t(title)}>
        <Button variant={patientAccounts ? 'ghost' : 'secondary'} aria-pressed={!patientAccounts} onClick={() => setPatientAccounts(false)}>{t(title)}</Button>
        <Button variant={patientAccounts ? 'secondary' : 'ghost'} aria-pressed={patientAccounts} onClick={() => setPatientAccounts(true)}>{t('patientAccounts')}</Button>
      </div>
      {resource.loading && <Loading />}
      <ErrorNotice error={resource.error} />
      {accounts && <Table label={t(patientAccounts ? 'patientAccounts' : title)} headings={[t('name'), t('email'), t('tenantUuid'), t('status'), t('actions')]} rows={accounts.map(item => [
        <bdi>{item.full_name ?? '—'}</bdi>, <bdi>{item.email}</bdi>, <bdi>{item.tenant_uuid ?? '—'}</bdi>, <Status value={item.status} />,
        <div className="actions">
          <Button variant="ghost" onClick={() => open({ kind: 'edit', account: item })}>{t('edit')}</Button>
          {item.status === 'Active' && <Button variant="secondary" onClick={() => open({ kind: 'deactivate', account: item })}>{t('deactivate')}</Button>}
        </div>,
      ])} />}
    </Panel>
    {dialog && <AccountDialog state={dialog} system={system} onClose={() => setDialog(undefined)} onSaved={() => {
      setDialog(undefined); setSaved(true); resource.refresh()
    }} />}
  </div>
}

// Provision a patient account for a confirmed patient UUID.
export function PatientAccount() {
  const { t } = useTranslation()
  const { request } = useSession()
  const action = useAction()
  const [invalid, setInvalid] = useState(false)
  const [account, setAccount] = useState<Account>()

  // Send the initial credentials through the authenticated patient-account endpoint.
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    const uuid = String(data.get('uuid')).trim()
    setInvalid(!isPublicUuid(uuid))
    setAccount(undefined)
    if (!isPublicUuid(uuid)) return
    void action.run(async () => {
      const created = await request<Account>('patients/' + uuid + '/account/', { method: 'POST', body: {
        email: String(data.get('email')).trim(), password: String(data.get('password')),
      } })
      form.reset()
      setAccount(created)
    })
  }
  return <div className="stack">
    <PageHeading title={t('patientAccount')} description={t('patientAccountHelp')} />
    <Panel><form className="stack" onSubmit={submit} aria-busy={action.busy}>
      <Field id="link-patient" label={t('patientUuid')}><input id="link-patient" name="uuid" dir="ltr" required /></Field>
      <Field id="link-email" label={t('email')}><input id="link-email" name="email" type="email" dir="ltr" maxLength={254} required /></Field>
      <Field id="link-password" label={t('initialPassword')}><input id="link-password" name="password" type="password" dir="ltr" autoComplete="new-password" maxLength={4096} required /></Field>
      {invalid && <Notice kind="error">{t('invalidUuid')}</Notice>}
      <ErrorNotice error={action.error} />
      {account && <Notice kind="success">{t('saved')} <bdi>{account.email}</bdi></Notice>}
      <div><Button type="submit" disabled={action.busy}>{t(action.busy ? 'working' : 'patientAccount')}</Button></div>
    </form></Panel>
  </div>
}
