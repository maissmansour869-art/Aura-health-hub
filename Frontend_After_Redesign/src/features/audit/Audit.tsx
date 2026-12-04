import { useState } from 'react'
import type { FormEvent } from 'react'
import { Filter, RefreshCw } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { isPublicUuid } from '../../shared/api/client'
import { useResource } from '../../shared/api/useResource'
import { Button, DateTime, ErrorNotice, Field, Loading, Notice, PageHeading, Panel, Table } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'

type AuditEvent = {
  action: string; entity: string; entity_id: string; outcome: string; ip_address: string
  created_at: string; user_uuid: string | null; tenant_uuid: string | null
}

const filters = [['action', 'action'], ['entity', 'entity'], ['outcome', 'outcome']] as const

// Display immutable audit events within the scope authorized by Django.
export function Audit() {
  const { t } = useTranslation()
  const { request } = useSession()
  const [query, setQuery] = useState('')
  const [validation, setValidation] = useState('')
  const resource = useResource<AuditEvent[]>(request, 'audit-logs/' + query)
  const events = resource.data

  // Send all supported audit filters to Django for scoped filtering.
  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const params = new URLSearchParams()
    for (const [key] of filters) {
      const value = String(form.get(key)).trim()
      if (value) params.set(key, value)
    }
    const start = String(form.get('created_from'))
    const end = String(form.get('created_until'))
    const tenant = String(form.get('tenant_uuid')).trim()
    const user = String(form.get('user_uuid')).trim()
    if (start && end && new Date(start) > new Date(end)) { setValidation('minDateOrder'); return }
    if ((tenant && !isPublicUuid(tenant)) || (user && !isPublicUuid(user))) {
      setValidation('invalidUuid'); return
    }
    if (start) params.set('created_from', new Date(start).toISOString())
    if (end) params.set('created_until', new Date(end).toISOString())
    if (tenant) params.set('tenant_uuid', tenant)
    if (user) params.set('user_uuid', user)
    const next = params.size ? '?' + params.toString() : ''
    setValidation('')
    if (next !== query) setQuery(next)
  }

  return <div className="stack">
    <PageHeading title={t('audit')} description={t('auditHelp')} actions={
      <Button variant="secondary" disabled={resource.loading} onClick={resource.refresh}><RefreshCw size={17} aria-hidden="true" />{t('refresh')}</Button>
    } />
    <Panel><form className="stack" onSubmit={apply}>
      <div className="form-grid">
        {filters.map(([field, label]) => <Field key={field} id={'audit-' + field} label={t(label)}>
          <input id={'audit-' + field} name={field} autoComplete="off" dir="auto" />
        </Field>)}
      </div>
      <div className="form-grid">
        <Field id="audit-from" label={t('from')}><input id="audit-from" name="created_from" type="datetime-local" /></Field>
        <Field id="audit-until" label={t('until')}><input id="audit-until" name="created_until" type="datetime-local" /></Field>
      </div>
      <fieldset><legend>{t('scopeFilters')}</legend><p className="muted">{t('scopeFilterHelp')}</p>
        <div className="form-grid">
          <Field id="audit-tenant" label={t('tenantUuid')}><input id="audit-tenant" name="tenant_uuid" dir="ltr" autoComplete="off" /></Field>
          <Field id="audit-user" label={t('actor')}><input id="audit-user" name="user_uuid" dir="ltr" autoComplete="off" /></Field>
        </div>
      </fieldset>
      {validation && <Notice kind="error">{t(validation)}</Notice>}
      <div><Button type="submit" disabled={resource.loading}><Filter size={17} aria-hidden="true" />{t('filters')}</Button></div>
    </form></Panel>
    <Panel>
      {resource.loading && <Loading />}
      <ErrorNotice error={resource.error} />
      {events && <Table label={t('audit')} headings={[t('timestamp'), t('action'), t('entity'), t('entityId'), t('outcome'), t('tenantUuid'), t('actor'), t('ip')]} rows={events.map(event => [
        <DateTime value={event.created_at} />, <bdi title={event.action}>{t(event.action, { defaultValue: event.action })}</bdi>, <bdi>{event.entity}</bdi>, <bdi>{event.entity_id || '—'}</bdi>,
        <bdi>{t(event.outcome, { defaultValue: event.outcome })}</bdi>, <bdi>{event.tenant_uuid ?? '—'}</bdi>, <bdi>{event.user_uuid ?? '—'}</bdi>, <bdi>{event.ip_address || '—'}</bdi>,
      ])} />}
    </Panel>
  </div>
}
