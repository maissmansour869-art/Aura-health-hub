import { useState } from 'react'
import type { FormEvent } from 'react'
import { ChevronDown, ClipboardPlus, FileHeart, Filter, FlaskConical, HeartPulse, Pill, ScanLine, Stethoscope, Syringe } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useResource } from '../../shared/api/useResource'
import { Button, DateTime, ErrorNotice, Field, Loading, Notice, Panel } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'
import { ClinicalContent } from './ClinicalContent'
import type { TimelineRecord } from './recordContracts'
import styles from './EntrySources.module.css'

const allFilters = { type: '', facility: '', from: '', until: '' }
const eventIcons = new Map([
  ['encounter', Stethoscope],
  ['diagnosis', ClipboardPlus],
  ['medication', Pill],
  ['medical_procedure', Syringe],
  ['vital_sign', HeartPulse],
  ['laboratory_result', FlaskConical],
  ['imaging_result', ScanLine],
])

function TimelineEvent({ entry }: { entry: TimelineRecord }) {
  const { t } = useTranslation()
  const Icon = eventIcons.get(entry.entry_type) ?? FileHeart
  const title = t('entry_' + entry.entry_type, { defaultValue: entry.entry_type || t('sourceMissing') })

  return <li className={styles.event} data-kind={entry.entry_type}>
    <span className={styles.marker}><Icon size={19} aria-hidden="true" /></span>
    <div className={styles.card}>
      <div className={styles.date}><DateTime value={entry.clinical_date} dateOnly /></div>
      {entry.content ? <details className={styles.details}>
        <summary className={styles.title}><bdi>{title}</bdi><ChevronDown size={17} aria-hidden="true" /></summary>
        <div className={'stack ' + styles.content}>
          <ClinicalContent kind={entry.entry_type} content={entry.content} includeEncounterSections />
        </div>
      </details> : <h3 className={styles.title}><bdi>{title}</bdi></h3>}
      <dl className={styles.sources}>
        <div><dt>{t('sourceFacility')}</dt><dd><bdi>{entry.facility_name || t('sourceMissing')}</bdi></dd></div>
        <div><dt>{t('sourceClinician')}</dt><dd><bdi>{entry.clinician_name || t('sourceMissing')}</bdi></dd></div>
      </dl>
    </div>
  </li>
}

export function EntrySources({ uuid, refreshKey }: { uuid: string; refreshKey: number }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const [opened, setOpened] = useState(false)
  const [filters, setFilters] = useState(allFilters)
  const [draft, setDraft] = useState(allFilters)
  const [badDates, setBadDates] = useState(false)
  const path = `patients/${uuid}/timeline/`
  const query = new URLSearchParams()
  if (filters.type) query.set('type', filters.type)
  if (filters.facility) query.set('facility', filters.facility)
  if (filters.from) query.set('date_from', filters.from)
  if (filters.until) query.set('date_to', filters.until)
  const resource = useResource<{ entries: TimelineRecord[] }>(request, opened ? path : null, refreshKey)
  const filtered = useResource<{ entries: TimelineRecord[] }>(request, opened && query.size ? path + '?' + query : null, refreshKey)
  const entries = resource.data?.entries ?? []
  const types = [...new Set(entries.map(entry => entry.entry_type).filter(Boolean))]
  const facilities = new Map(entries.flatMap(entry => entry.tenant_id == null ? [] : [[entry.tenant_id, entry.facility_name]]))
  const rows = query.size ? filtered.data?.entries : resource.data?.entries
  const ordered = rows?.slice().sort((first, second) => second.clinical_date.localeCompare(first.clinical_date))

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const invalid = Boolean(draft.from && draft.until && draft.from > draft.until)
    setBadDates(invalid)
    if (!invalid) setFilters(draft)
  }

  if (!opened) return <div><Button variant="secondary" onClick={() => setOpened(true)}>{t('viewEntrySources')}</Button></div>
  return <Panel title={t('clinicalTimeline')} description={t('clinicalTimelineHelp')}>
    <div className="stack">
      {resource.loading && <Loading />}
      <ErrorNotice error={resource.error} />
      {resource.error != null && <div><Button variant="secondary" onClick={resource.refresh}>{t('retry')}</Button></div>}
      {resource.data && <>
        <form className={'stack ' + styles.filters} onSubmit={apply} onChange={() => setBadDates(false)} onReset={event => {
          event.preventDefault()
          setDraft(allFilters)
          setFilters(allFilters)
          setBadDates(false)
        }}>
          <div className="form-grid">
            <Field id="timeline-type" label={t('entryType')}>
              <select id="timeline-type" value={draft.type} onChange={event => setDraft({ ...draft, type: event.target.value })}>
                <option value="">{t('allEntryTypes')}</option>
                {types.map(type => <option value={type} key={type}>{t('entry_' + type, { defaultValue: type })}</option>)}
              </select>
            </Field>
            <Field id="timeline-facility" label={t('sourceFacility')}>
              <select id="timeline-facility" value={draft.facility} dir="auto"
                onChange={event => setDraft({ ...draft, facility: event.target.value })}>
                <option value="">{t('allFacilities')}</option>
                {[...facilities].map(([key, name]) => <option value={key} key={key}>{name || t('sourceMissing')}</option>)}
              </select>
            </Field>
            <Field id="timeline-start" label={t('from')}>
              <input id="timeline-start" type="date" value={draft.from} dir="ltr" onChange={event => setDraft({ ...draft, from: event.target.value })} />
            </Field>
            <Field id="timeline-end" label={t('until')}>
              <input id="timeline-end" type="date" value={draft.until} dir="ltr" onChange={event => setDraft({ ...draft, until: event.target.value })} />
            </Field>
          </div>
          {badDates && <Notice kind="error">{t('minDateOrder')}</Notice>}
          <div className="actions">
            <Button type="submit"><Filter size={17} aria-hidden="true" />{t('filters')}</Button>
            <Button type="reset" variant="secondary">{t('clearTimelineFilters')}</Button>
          </div>
        </form>
        {filtered.loading && <Loading />}
        <ErrorNotice error={filtered.error} />
        {filtered.error != null && <div><Button variant="secondary" onClick={filtered.refresh}>{t('retry')}</Button></div>}
        {ordered && (ordered.length ? <ol className={styles.timeline} role="list" aria-label={t('entrySources')}>
          {ordered.map((entry, index) => <TimelineEvent entry={entry} key={entry.public_uuid ?? index} />)}
        </ol> : <p className="empty" role="status">{t('noRows')}</p>)}
      </>}
    </div>
  </Panel>
}
