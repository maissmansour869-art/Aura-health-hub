import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Download, Plus } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { ApiError, isPublicUuid } from '../../shared/api/client'
import { useAction } from '../../shared/api/useAction'
import { useMutation } from '../../shared/api/useMutation'
import { useResource } from '../../shared/api/useResource'
import { Button, DateTime, Dialog, ErrorNotice, Field, Loading, Notice, Panel, Status, Table } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'
import { ClinicalRecordForm } from './ClinicalRecordForm'
import { ClinicalContent } from './ClinicalContent'
import { EncounterForm } from './EncounterForm'
import { attachmentFormats, isRecordKind, recordTypes } from './recordContracts'
import type { EntryKind, RecordVersion, TimelineRecord } from './recordContracts'

function AttachmentDownload({ uuid }: { uuid: string }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const action = useAction()
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  function download() {
    void action.run(async () => {
      const controller = new AbortController()
      active.current = controller
      const file = await request<Blob>(`attachments/${uuid}/`, { responseType: 'blob', signal: controller.signal })
      if (controller.signal.aborted) return
      if (!Object.hasOwn(attachmentFormats, file.type)) throw new ApiError(502, 'REQUEST_FAILED')
      const url = URL.createObjectURL(file)
      const link = document.createElement('a')
      link.href = url
      link.download = file instanceof File ? file.name :
        `attachment-${uuid}.${attachmentFormats[file.type as keyof typeof attachmentFormats]}`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    })
  }

  return <div className="stack">
    <div><Button variant="secondary" disabled={action.busy} onClick={download}>
      <Download size={17} aria-hidden="true" />{t(action.busy ? 'working' : 'downloadClinicalFile')}
    </Button></div>
    <ErrorNotice error={action.error} />
  </div>
}

function RecordDetail({ uuid, kind, onClose, onCorrected, onSigned }: {
  uuid: string; kind: EntryKind; onClose: () => void; onCorrected: () => void; onSigned: () => void
}) {
  const { t } = useTranslation()
  const { request } = useSession()
  const [mode, setMode] = useState<'history' | 'correction' | null>(null)
  const [selectedNumber, setSelectedNumber] = useState<number>()
  const [signed, setSigned] = useState(false)
  const path = `clinical-entries/${uuid}/`
  const detail = useResource<TimelineRecord>(request, path)
  const versions = useResource<RecordVersion[]>(request, mode ? path + 'versions/' : null)
  const mutation = useMutation(request)
  const latest = versions.data?.at(-1)
  const selected = selectedNumber === undefined ? latest : versions.data?.find(version => version.version_number === selectedNumber)
  const attachment = detail.data?.content?.attachment_uuid
  const canSign = Boolean(detail.data && selected && selected === latest && selected.status === 'unsigned')

  function sign(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSign || !selected) return
    void mutation.save(path + 'sign/', 'POST', { version_number: selected.version_number }, () => {
      detail.refresh()
      versions.refresh()
      setSigned(true)
      onSigned()
    })
  }

  return <Dialog title={t('entry_' + kind)} onClose={onClose} blockCloseWhileBusy>
    <div className="stack">
      {detail.loading && <Loading />}
      <ErrorNotice error={detail.error} />
      {detail.error != null && <div><Button variant="secondary" onClick={detail.refresh}>{t('retry')}</Button></div>}
      {detail.data && <>
        <ClinicalContent kind={kind} content={detail.data.content} includeEncounterSections />
        <dl className="detail-list">
          <dt>{t('sourceFacility')}</dt><dd><bdi>{detail.data.facility_name || t('sourceMissing')}</bdi></dd>
          <dt>{t('sourceClinician')}</dt><dd><bdi>{detail.data.clinician_name || t('sourceMissing')}</bdi></dd>
        </dl>
        <div className="actions">
          {mode !== 'history' && <Button variant="secondary" onClick={() => { setSelectedNumber(undefined); setMode('history') }}>{t('versionHistory')}</Button>}
          {detail.data.status === 'signed' && mode !== 'correction' &&
            <Button variant="secondary" disabled={mutation.busy} onClick={() => setMode('correction')}>{t('prepareCorrection')}</Button>}
        </div>
      </>}
      {typeof attachment === 'string' && isPublicUuid(attachment) && <AttachmentDownload uuid={attachment} />}
      {signed && <Notice kind="success">{t('entrySigned')}</Notice>}
      {versions.loading && <Loading />}
      <ErrorNotice error={versions.error} />
      {versions.error != null && <div><Button variant="secondary" onClick={versions.refresh}>{t('retry')}</Button></div>}
      {mode === 'history' && versions.data && <Panel title={t('versionHistory')}>
        <div className="stack">
          <Table label={t('versionHistory')} headings={[t('versionNumber'), t('status'), t('actions')]}
            rows={versions.data.map(version => [
              version.version_number, <Status value={version.status} />,
              <Button variant="secondary" disabled={mutation.busy} aria-pressed={version === selected}
                onClick={() => setSelectedNumber(version.version_number)}>{t('reviewVersion')}</Button>,
            ])} />
          {selected && <section className="stack">
            <h3>{t('clinicalVersion', { number: selected.version_number })}</h3>
            <dl className="detail-list">
              {selected.created_at && <><dt>{t('createdVersionAt')}</dt><dd><DateTime value={selected.created_at} /></dd></>}
              {selected.signed_at && <><dt>{t('signedVersionAt')}</dt><dd><DateTime value={selected.signed_at} /></dd></>}
              {selected.correction_reason && <><dt>{t('correctionReason')}</dt><dd><bdi>{selected.correction_reason}</bdi></dd></>}
            </dl>
            <ClinicalContent kind={kind} content={selected.snapshot} includeEncounterSections />
          </section>}
          {canSign && <form className="stack" onSubmit={sign} aria-busy={mutation.busy}>
            <p className="muted">{t('signVersionHelp', { number: selected?.version_number })}</p>
            <div><Button type="submit" disabled={mutation.busy}>{t(mutation.busy ? 'working' : 'signVersion')}</Button></div>
          </form>}
          <ErrorNotice error={mutation.error} />
        </div>
      </Panel>}
      {mode === 'correction' && versions.data && latest?.status !== 'signed' && <Notice>{t('correctionUnavailable')}</Notice>}
      {mode === 'correction' && detail.data?.status === 'signed' && latest?.status === 'signed' &&
        (kind === 'encounter'
          ? <EncounterForm uuid={uuid} correction={latest} onCancel={() => setMode('history')} onSaved={onCorrected} />
          : <ClinicalRecordForm kind={kind} correction={{ uuid, version: latest }} onCancel={() => setMode('history')} onSaved={onCorrected} />)}
    </div>
  </Dialog>
}

export function ClinicalRecords({ uuid, refreshKey, onChanged }: { uuid: string; refreshKey: number; onChanged: () => void }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const [open, setOpen] = useState(false)
  const [kind, setKind] = useState<EntryKind>('allergy')
  const [creating, setCreating] = useState(false)
  const [view, setView] = useState<{ uuid: string; kind: EntryKind }>()
  const [saved, setSaved] = useState<string>()
  const resource = useResource<{ entries: TimelineRecord[] }>(request, open ? `patients/${uuid}/timeline/` : null, refreshKey)
  const rows = resource.data?.entries.filter(record => record.entry_type === kind)

  function complete(message: string) {
    setSaved(message)
    setCreating(false)
    setView(undefined)
    onChanged()
  }

  if (!open) return <div><Button variant="secondary" onClick={() => setOpen(true)}>{t('manageClinicalRecords')}</Button></div>
  return <Panel title={t('manageClinicalRecords')}>
    <div className="stack">
      <div className="form-grid">
        <Field id="clinical-record-type" label={t('entryType')}>
          <select id="clinical-record-type" value={kind} onChange={event => {
            if (isRecordKind(event.target.value) || event.target.value === 'encounter') {
              setKind(event.target.value)
              setSaved(undefined)
            }
          }}>
            {Object.keys(recordTypes).map(value => <option value={value} key={value}>{t('entry_' + value)}</option>)}
            <option value="encounter">{t('entry_encounter')}</option>
          </select>
        </Field>
      </div>
      {kind !== 'encounter' && <div><Button onClick={() => { setSaved(undefined); setCreating(true) }}><Plus size={18} aria-hidden="true" />{t('addClinicalRecord')}</Button></div>}
      {saved && <Notice kind="success">{t(saved)}</Notice>}
      {resource.loading && <Loading />}
      <ErrorNotice error={resource.error} />
      {resource.error != null && <div><Button variant="secondary" onClick={resource.refresh}>{t('retry')}</Button></div>}
      {rows && <Table label={t('entry_' + kind)}
        headings={[t('clinicalDate'), t('recordName'), t('sourceFacility'), t('sourceClinician'), t('actions')]}
        rows={rows.map(record => {
          const entryUuid = record.public_uuid
          const name = record.content?.[kind === 'encounter' ? 'complaint' : recordTypes[kind].title]
          return [
            <DateTime value={record.clinical_date} dateOnly />,
            <bdi>{typeof name === 'string' && name ? name : t('sourceMissing')}</bdi>,
            <bdi>{record.facility_name || t('sourceMissing')}</bdi>,
            <bdi>{record.clinician_name || t('sourceMissing')}</bdi>,
            entryUuid && isPublicUuid(entryUuid)
              ? <Button variant="secondary" onClick={() => { setSaved(undefined); setView({ uuid: entryUuid, kind }) }}>{t('viewRecordDetails')}</Button>
              : <span className="muted">{t('clinicalDetailsUnavailable')}</span>,
          ]
        })} />}
    </div>
    {creating && kind !== 'encounter' && <Dialog title={t('entry_' + kind)} onClose={() => setCreating(false)} blockCloseWhileBusy>
      <ClinicalRecordForm kind={kind} patientUuid={uuid} onCancel={() => setCreating(false)} onSaved={() => complete('saved')} />
    </Dialog>}
    {view && <RecordDetail {...view} onClose={() => setView(undefined)}
      onCorrected={() => complete('correctionSaved')} onSigned={onChanged} />}
  </Panel>
}
