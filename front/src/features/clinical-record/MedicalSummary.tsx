import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useResource } from '../../shared/api/useResource'
import { Button, DateTime, ErrorNotice, Loading, Panel, Status } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'
import { ClinicalContent } from './ClinicalContent'
import type { TimelineRecord } from './recordContracts'

const groups = ['allergies', 'chronic_conditions', 'recent_diagnoses', 'history', 'vitals', 'procedures', 'care_plans'] as const
type Summary = { patient_uuid: string } & Record<(typeof groups)[number], TimelineRecord[]>

export function MedicalSummary({ uuid, refreshKey }: { uuid: string; refreshKey: number }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const [open, setOpen] = useState(false)
  const resource = useResource<Summary>(request, open ? `patients/${uuid}/summary/` : null, refreshKey)
  if (!open) return <div><Button variant="secondary" onClick={() => setOpen(true)}>{t('medicalSummary')}</Button></div>
  return <Panel title={t('medicalSummary')}>
    <div className="stack">
      <div className="actions">
        <Button variant="secondary" onClick={() => setOpen(false)}>{t('close')}</Button>
        {resource.data && <Button variant="ghost" onClick={resource.refresh}>{t('refreshSummary')}</Button>}
      </div>
      {resource.loading && <Loading />}
      <ErrorNotice error={resource.error} />
      {resource.error != null && <div><Button variant="secondary" onClick={resource.refresh}>{t('retry')}</Button></div>}
      {resource.data && groups.map((group, index) => {
        const entries = resource.data?.[group] ?? []
        return <details className="panel summary-section" key={group} open={index < 2}>
          <summary><strong>{t('summary_' + group)}</strong></summary>
          {entries.length === 0 ? <p className="muted">{t('noRows')}</p> : <div className="stack">
            {entries.map((entry, item) => <article className="panel stack" key={entry.public_uuid ?? item}>
              <div className="actions">
                <DateTime value={entry.clinical_date} dateOnly />
                {entry.status && <Status value={entry.status} />}
              </div>
              <ClinicalContent kind={entry.entry_type} content={entry.content} />
              <dl className="detail-list">
                <dt>{t('sourceFacility')}</dt><dd><bdi>{entry.facility_name || t('sourceMissing')}</bdi></dd>
                <dt>{t('sourceClinician')}</dt><dd><bdi>{entry.clinician_name || t('sourceMissing')}</bdi></dd>
              </dl>
            </article>)}
          </div>}
        </details>
      })}
    </div>
  </Panel>
}
