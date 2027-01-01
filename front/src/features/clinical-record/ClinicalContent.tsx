import { Fragment } from 'react'
import { useTranslation } from 'react-i18next'
import { DateTime } from '../../shared/ui'
import { contentRows, isRecordKind, recordFields } from './recordContracts'
import type { RecordContent } from './recordContracts'

const summaryFields: Record<string, readonly { name: string; label: string; type?: string }[]> = {
  encounter: [
    { name: 'encounter_date', label: 'encounterDate', type: 'date' },
    { name: 'complaint', label: 'complaint' },
    { name: 'treatment_plan', label: 'treatmentPlan' },
  ],
  diagnosis: [{ name: 'description', label: 'diagnosisDescription' }, { name: 'diagnosis_status', label: 'diagnosisStatus' }],
  vital_sign: [{ name: 'type', label: 'vitalType' }, { name: 'value', label: 'measurement' }, { name: 'unit', label: 'unit' }],
  medical_history: [{ name: 'history_type', label: 'historyType' }, { name: 'description', label: 'recordDescription' }],
  medical_procedure: [
    { name: 'procedure_name', label: 'procedureName' },
    { name: 'procedure_date', label: 'clinicalDate', type: 'date' },
    { name: 'description', label: 'recordDescription' },
  ],
}

const encounterSections = [
  ['vitals', 'vital_sign'], ['diagnoses', 'diagnosis'], ['history', 'medical_history'], ['procedures', 'medical_procedure'],
] as const

export function ClinicalContent({ kind, content, includeEncounterSections = false }: {
  kind: string; content?: RecordContent; includeEncounterSections?: boolean
}) {
  const { t } = useTranslation()
  if (!content) return null
  const fields = isRecordKind(kind) ? recordFields(kind) : summaryFields[kind] ?? []
  const values = fields.flatMap(field => {
    const value = content[field.name]
    return typeof value === 'string' && value !== '' || typeof value === 'number' ? [{ field, value }] : []
  })
  return <>
    {values.length > 0 && <dl className="detail-list">
      {values.map(({ field, value }) => <Fragment key={field.name}>
        <dt>{t(field.label)}</dt>
        <dd>{field.type === 'date' && typeof value === 'string' ? <DateTime value={value} dateOnly /> :
          <bdi>{field.name === 'history_type' && (value === 'family' || value === 'social') ? t('history_' + value) : value}</bdi>}</dd>
      </Fragment>)}
    </dl>}
    {kind === 'encounter' && includeEncounterSections && encounterSections.map(([key, entryType]) => {
      const entries = contentRows(content[key])
      return entries.length > 0 && <section className="stack" key={key}>
        <h3>{t('summary_' + key)}</h3>
        {entries.map((entry, index) => <ClinicalContent key={index} kind={entryType} content={entry} />)}
      </section>
    })}
  </>
}
