import { useId, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Plus } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useMutation } from '../../shared/api/useMutation'
import { Button, ErrorNotice, Field, Notice, Panel } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'
import { contentRows } from './recordContracts'
import type { RecordContent, RecordVersion } from './recordContracts'
import { ReferenceCodePicker } from './ReferenceCodes'

const rowFields = {
  vital: [
    { name: 'vital_type', label: 'vitalType', maxLength: 100 },
    { name: 'vital_value', label: 'measurement', maxLength: undefined },
    { name: 'vital_unit', label: 'unit', maxLength: 40 },
  ],
  diagnosis: [
    { name: 'diagnosis_description', label: 'diagnosisDescription', maxLength: 500 },
    { name: 'diagnosis_status', label: 'diagnosisStatus', maxLength: 60 },
  ],
  history: [
    { name: 'history_type', label: 'historyType', maxLength: undefined },
    { name: 'history_description', label: 'recordDescription', maxLength: 4000 },
  ],
  procedure: [
    { name: 'procedure_name', label: 'procedureName', maxLength: 200 },
    { name: 'procedure_description', label: 'recordDescription', maxLength: 4000 },
    { name: 'procedure_date', label: 'procedureDate', maxLength: undefined },
  ],
}

type Props = { uuid: string; correction?: never; onSaved?: () => void; onCancel?: never } |
  { uuid: string; correction: RecordVersion; onSaved: () => void; onCancel: () => void }

function fieldValue(content: RecordContent | undefined, name: string) {
  const value = content?.[name]
  return typeof value === 'string' || typeof value === 'number' ? value : undefined
}

export function EncounterForm({ uuid, correction, onSaved, onCancel }: Props) {
  const { t } = useTranslation()
  const { request } = useSession()
  const prefix = useId()
  const original = correction?.snapshot
  const originalVitals = contentRows(original?.vitals)
  const originalDiagnoses = contentRows(original?.diagnoses)
  const originalHistory = contentRows(original?.history)
  const originalProcedures = contentRows(original?.procedures)
  const nextRow = useRef(Math.max(originalVitals.length, originalDiagnoses.length, originalHistory.length, originalProcedures.length))
  const [open, setOpen] = useState(false)
  const [saved, setSaved] = useState(false)
  const [vitals, setVitals] = useState(() => originalVitals.map((_, index) => index))
  const [diagnoses, setDiagnoses] = useState(() => originalDiagnoses.map((_, index) => index))
  const [history, setHistory] = useState(() => originalHistory.map((_, index) => index))
  const [procedures, setProcedures] = useState(() => originalProcedures.map((_, index) => index))
  const [invalidReason, setInvalidReason] = useState(false)
  const mutation = useMutation(request)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    const text = (name: string) => String(fields.get(name) ?? '').trim()
    const codes = (kind: string, row: number) => {
      const selected = fields.getAll(`${kind}_codes-${row}`).map(String)
      return selected.length ? selected : undefined
    }
    const body = {
      encounter_date: text('encounter_date'),
      complaint: text('complaint'),
      treatment_plan: text('treatment_plan'),
      vitals: vitals.map(row => ({
        type: text('vital_type-' + row), value: Number(text('vital_value-' + row)), unit: text('vital_unit-' + row),
        code_uuids: codes('vital', row),
      })),
      diagnoses: diagnoses.map(row => ({
        description: text('diagnosis_description-' + row), diagnosis_status: text('diagnosis_status-' + row),
        code_uuids: codes('diagnosis', row),
      })),
      history: history.map(row => ({
        history_type: text('history_type-' + row), description: text('history_description-' + row),
      })),
      procedures: procedures.map(row => ({
        procedure_name: text('procedure_name-' + row), description: text('procedure_description-' + row),
        procedure_date: text('procedure_date-' + row), code_uuids: codes('procedure', row),
      })),
    }
    if (correction && onSaved) {
      const reason = text('correction_reason')
      setInvalidReason(!reason)
      if (!reason) return
      void mutation.save(`clinical-entries/${uuid}/corrections/`, 'POST', {
        base_version_number: correction.version_number,
        correction_reason: reason,
        content: body,
      }, onSaved)
      return
    }
    void mutation.save(`patients/${uuid}/encounters/`, 'POST', body, () => {
      form.reset()
      setVitals([])
      setDiagnoses([])
      setHistory([])
      setProcedures([])
      setSaved(true)
      onSaved?.()
    })
  }

  if (!open && !correction) return <div><Button onClick={() => setOpen(true)}><Plus size={18} aria-hidden="true" />{t('addEncounter')}</Button></div>
  const form = <form className="stack" onSubmit={submit} onChange={() => { setSaved(false); setInvalidReason(false) }} aria-busy={mutation.busy}>
      <fieldset className="stack plain-fields" disabled={mutation.busy}>
        <Field id={prefix + '-date'} label={t('encounterDate')}>
          <input id={prefix + '-date'} name="encounter_date" type="date" defaultValue={fieldValue(original, 'encounter_date')} required dir="ltr" />
        </Field>
        <Field id={prefix + '-complaint'} label={t('complaint')}>
          <textarea id={prefix + '-complaint'} name="complaint" defaultValue={fieldValue(original, 'complaint')} maxLength={4000} required dir="auto" />
        </Field>
        <Field id={prefix + '-plan'} label={t('treatmentPlan')}>
          <textarea id={prefix + '-plan'} name="treatment_plan" defaultValue={fieldValue(original, 'treatment_plan')} maxLength={4000} required dir="auto" />
        </Field>
        {([
          ['vital', 'vitals', 'vitalRow', 'addVital', vitals, setVitals, originalVitals],
          ['diagnosis', 'diagnoses', 'diagnosisRow', 'addDiagnosis', diagnoses, setDiagnoses, originalDiagnoses],
          ['history', 'summary_history', 'historyRow', 'addHistory', history, setHistory, originalHistory],
          ['procedure', 'summary_procedures', 'procedureRow', 'addProcedure', procedures, setProcedures, originalProcedures],
        ] as const).map(([kind, title, rowTitle, addLabel, rows, setRows, previousRows]) =>
          <fieldset className="stack" key={kind}>
            <legend>{t(title)}</legend>
            {rows.map((row, index) => <fieldset className="stack" key={row}>
              <legend>{t(rowTitle, { number: index + 1 })}</legend>
              <div className="form-grid">
                {rowFields[kind].map(({ name, label, maxLength }) => {
                  const id = `${prefix}-${name}-${row}`
                  const numeric = name === 'vital_value'
                  const previous = previousRows[row]
                  const originalKey = kind === 'vital' ? name.slice('vital_'.length) :
                    name.endsWith('_description') ? 'description' : name
                  const props = { id, name: name + '-' + row, required: true, defaultValue: fieldValue(previous, originalKey) }
                  return <Field key={id} id={id} label={t(label)}>
                    {name === 'history_type' ? <select {...props}>
                      <option value="family">{t('history_family')}</option>
                      <option value="social">{t('history_social')}</option>
                    </select> : <input {...props}
                      type={name === 'procedure_date' ? 'date' : numeric ? 'number' : 'text'}
                      step={numeric ? 'any' : undefined} maxLength={maxLength}
                      dir={numeric || name === 'procedure_date' ? 'ltr' : 'auto'} />}
                  </Field>
                })}
              </div>
              {kind !== 'history' && <ReferenceCodePicker name={`${kind}_codes-${row}`} initial={previousRows[row]?.code_uuids} />}
              <div><Button variant="ghost" onClick={() => setRows(current => current.filter(item => item !== row))}>{t('removeRow')}</Button></div>
            </fieldset>)}
            <div><Button variant="secondary" disabled={rows.length >= 100} onClick={() => {
              const row = nextRow.current++
              setRows(current => [...current, row])
            }}>{t(addLabel)}</Button></div>
          </fieldset>)}
        {correction && <Field id={prefix + '-reason'} label={t('correctionReason')}>
          <textarea id={prefix + '-reason'} name="correction_reason" required maxLength={4000} dir="auto" />
        </Field>}
      </fieldset>
      {invalidReason && <Notice kind="error">{t('error_VALIDATION_FAILED')}</Notice>}
      <ErrorNotice error={mutation.error} />
      {saved && <Notice kind="success">{t('encounterSaved')}</Notice>}
      <div className="actions">
        <Button type="submit" disabled={mutation.busy}>{t(mutation.busy ? 'working' : correction ? 'save' : 'saveEncounter')}</Button>
        {correction && <Button variant="secondary" disabled={mutation.busy} onClick={onCancel}>{t('cancel')}</Button>}
      </div>
    </form>
  return correction ? form : <Panel title={t('addEncounter')}>{form}</Panel>
}
