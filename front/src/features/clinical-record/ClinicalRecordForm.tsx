import { useId, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation } from '../../shared/api/useMutation'
import { useResource } from '../../shared/api/useResource'
import { Button, ErrorNotice, Field, Loading, Notice } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'
import { attachmentFormats, recordFields, recordTypes } from './recordContracts'
import type { RecordContent, RecordKind, RecordVersion, TimelineRecord } from './recordContracts'
import { ReferenceCodePicker } from './ReferenceCodes'

type Props = {
  kind: RecordKind
  onSaved: () => void
  onCancel: () => void
} & ({ patientUuid: string; correction?: never } | { patientUuid?: never; correction: { uuid: string; version: RecordVersion } })

export function ClinicalRecordForm({ kind, patientUuid, correction, onSaved, onCancel }: Props) {
  const { t } = useTranslation()
  const { request } = useSession()
  const mutation = useMutation(request)
  const id = useId()
  const fileInput = useRef<HTMLInputElement>(null)
  const [issue, setIssue] = useState<string>()
  const fields = recordFields(kind)
  const config = recordTypes[kind]
  const original = correction?.version.snapshot
  const encounters = useResource<{ entries: TimelineRecord[] }>(request,
    config.attachment && patientUuid ? `patients/${patientUuid}/timeline/?type=encounter` : null)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const text = (name: string) => String(form.get(name) ?? '').trim()
    const content: RecordContent = {}
    for (const field of fields) {
      const value = text(field.name)
      if (!value && !field.optional) {
        setIssue('error_VALIDATION_FAILED')
        return
      }
      if (value) content[field.name] = value
    }

    const file = fileInput.current?.files?.[0]
    if (file && (!Object.hasOwn(attachmentFormats, file.type) || file.size === 0 || file.size > 10 * 1024 * 1024)) {
      setIssue('invalidClinicalFile')
      return
    }
    const hasAttachment = Boolean(file || original?.attachment_uuid)
    if (kind !== 'allergy') {
      const codes = form.getAll('code_uuids').map(String)
      if (codes.length) content.code_uuids = codes
    }
    const encounter = text('encounter_uuid')
    if (encounter) content.encounter_uuid = encounter
    if (kind === 'laboratory_result' && ((!hasAttachment || content.value || content.unit) && !(content.value && content.unit))) {
      setIssue('labRequiredData')
      return
    }
    if (kind === 'imaging_result' && !hasAttachment && !content.findings && !content.impression) {
      setIssue('imagingRequiredData')
      return
    }

    setIssue(undefined)
    if (correction) {
      const correctionReason = text('correction_reason')
      if (!correctionReason) {
        setIssue('error_VALIDATION_FAILED')
        return
      }
      if (original?.encounter_uuid) content.encounter_uuid = original.encounter_uuid
      void mutation.save(`clinical-entries/${correction.uuid}/corrections/`, 'POST', {
        base_version_number: correction.version.version_number,
        correction_reason: correctionReason,
        content,
      }, onSaved)
      return
    }
    void mutation.save(`patients/${patientUuid}/${config.path}/`, 'POST', content, onSaved, file)
  }

  return <form className="stack" onSubmit={submit} onChange={() => setIssue(undefined)} aria-busy={mutation.busy}>
    <fieldset className="stack plain-fields" disabled={mutation.busy}>
      <div className="form-grid">
        {fields.map(field => {
          const fieldId = id + '-' + field.name
          const value = original?.[field.name]
          const props = { id: fieldId, name: field.name, required: !field.optional,
            defaultValue: typeof value === 'string' ? value : undefined, maxLength: field.maxLength }
          return <Field key={field.name} id={fieldId} label={t(field.label)}>
            {field.type === 'long' ? <textarea {...props} dir="auto" /> :
              <input {...props} type={field.type === 'date' ? 'date' : 'text'} dir={field.type === 'date' ? 'ltr' : 'auto'} />}
          </Field>
        })}
      </div>
      {kind !== 'allergy' && <ReferenceCodePicker name="code_uuids" initial={original?.code_uuids} />}
      {config.attachment && !correction && <>
        <Field id={id + '-encounter'} label={t('linkedEncounter')}>
          <select id={id + '-encounter'} name="encounter_uuid" disabled={!encounters.data}>
            <option value="">{t('noLinkedEncounter')}</option>
            {encounters.data?.entries.map(entry => <option key={entry.public_uuid} value={entry.public_uuid}>
              {entry.clinical_date} · {String(entry.content?.complaint ?? '')}
            </option>)}
          </select>
        </Field>
        {encounters.loading && <Loading />}
        <ErrorNotice error={encounters.error} />
        {encounters.error != null && <div><Button variant="secondary" onClick={encounters.refresh}>{t('retry')}</Button></div>}
      </>}
      {config.attachment && !correction && <Field id={id + '-file'} label={t('medicalAttachment')}>
        <input ref={fileInput} id={id + '-file'} type="file" accept={Object.keys(attachmentFormats).join(',')}
          aria-describedby={id + '-file-help'} />
        <p id={id + '-file-help'} className="muted">{t(kind === 'laboratory_result' ? 'labAttachmentHelp' : 'imagingAttachmentHelp')}</p>
      </Field>}
      {correction && <Field id={id + '-reason'} label={t('correctionReason')}>
        <textarea id={id + '-reason'} name="correction_reason" required maxLength={4000} dir="auto" />
      </Field>}
    </fieldset>
    {issue && <Notice kind="error">{t(issue)}</Notice>}
    <ErrorNotice error={mutation.error} />
    <div className="actions">
      <Button type="submit" disabled={mutation.busy}>{t(mutation.busy ? 'working' : 'save')}</Button>
      <Button variant="secondary" onClick={onCancel} disabled={mutation.busy}>{t('cancel')}</Button>
    </div>
  </form>
}
