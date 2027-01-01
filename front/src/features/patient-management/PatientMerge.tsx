import { useState } from 'react'
import type { FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isPublicUuid } from '../../shared/api/client'
import { useMutation } from '../../shared/api/useMutation'
import { Button, DateTime, Dialog, ErrorNotice, Field, Notice, PageHeading, Panel, Status } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'

type MergeInput = { source_public_uuid: string; target_public_uuid: string; reason: string }
export type MergeReceipt = Omit<MergeInput, 'reason'> & {
  uuid: string; status: string; merged_at: string | null; reversed_at: string | null
}

export function PatientMerge() {
  const { t } = useTranslation()
  const { request } = useSession()
  const mutation = useMutation(request)
  const [review, setReview] = useState<MergeInput>()
  const [receipt, setReceipt] = useState<MergeReceipt>()
  const [submitted, setSubmitted] = useState<MergeInput>()
  const [issue, setIssue] = useState('')

  function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const source = String(data.get('source')).trim().toLowerCase()
    const target = String(data.get('target')).trim().toLowerCase()
    const reason = String(data.get('reason')).trim()
    if (!isPublicUuid(source) || !isPublicUuid(target)) {
      setIssue('invalidUuid')
      return
    }
    if (source === target || !reason) {
      setIssue(source === target ? 'mergeDistinctPatients' : 'error_VALIDATION_FAILED')
      return
    }
    setIssue('')
    setReview({ source_public_uuid: source, target_public_uuid: target, reason })
  }

  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!review) return
    setSubmitted(review)
    void mutation.save<MergeReceipt>('patient-merges/', 'POST', review, result => {
      setReceipt(result)
      setReview(undefined)
    })
  }

  function closeReview() {
    if (!mutation.busy) setReview(undefined)
  }

  return <div className="stack">
    <PageHeading title={t('mergePatients')} description={t('mergePatientsHelp')} />
    {receipt ? <Panel title={t('mergeReceipt')}>
      <div className="stack">
        <Notice kind="success">{t('mergeComplete')}</Notice>
        <dl className="detail-list">
          <dt>{t('mergeReference')}</dt><dd><bdi>{receipt.uuid}</bdi></dd>
          <dt>{t('mergeSourceUuid')}</dt><dd><bdi>{receipt.source_public_uuid}</bdi></dd>
          <dt>{t('mergeTargetUuid')}</dt><dd><bdi>{receipt.target_public_uuid}</bdi></dd>
          <dt>{t('status')}</dt><dd><Status value={receipt.status} /></dd>
          {receipt.merged_at && <><dt>{t('timestamp')}</dt><dd><DateTime value={receipt.merged_at} /></dd></>}
        </dl>
        <div><Button variant="secondary" onClick={() => setReceipt(undefined)}>{t('startAnotherMerge')}</Button></div>
      </div>
    </Panel> : <Panel>
      <form className="stack" onSubmit={prepare} onChange={() => setIssue('')}>
        <div className="form-grid">
          <Field id="merge-source" label={t('mergeSourceUuid')}>
            <input id="merge-source" name="source" required autoComplete="off" dir="ltr" />
          </Field>
          <Field id="merge-target" label={t('mergeTargetUuid')}>
            <input id="merge-target" name="target" required autoComplete="off" dir="ltr" />
          </Field>
        </div>
        <Field id="merge-reason" label={t('mergeReason')}>
          <textarea id="merge-reason" name="reason" dir="auto" required maxLength={4000} />
        </Field>
        {issue && <Notice kind="error">{t(issue)}</Notice>}
        <div><Button type="submit">{t('reviewPatientMerge')}</Button></div>
      </form>
    </Panel>}
    {review && <Dialog title={t('reviewPatientMerge')} onClose={closeReview} blockCloseWhileBusy>
      <form className="stack" onSubmit={confirm} aria-busy={mutation.busy}>
        <Notice>{t('confirmPatientMerge')}</Notice>
        <dl className="detail-list">
          <dt>{t('mergeSourceUuid')}</dt><dd><bdi>{review.source_public_uuid}</bdi></dd>
          <dt>{t('mergeTargetUuid')}</dt><dd><bdi>{review.target_public_uuid}</bdi></dd>
          <dt>{t('mergeReason')}</dt><dd><bdi>{review.reason}</bdi></dd>
        </dl>
        {submitted?.source_public_uuid === review.source_public_uuid &&
          submitted.target_public_uuid === review.target_public_uuid &&
          submitted.reason === review.reason && <ErrorNotice error={mutation.error} />}
        <div className="actions">
          <Button type="submit" disabled={mutation.busy}>{t(mutation.busy ? 'working' : 'confirmMergeAction')}</Button>
          <Button variant="secondary" disabled={mutation.busy} onClick={closeReview}>{t('cancel')}</Button>
        </div>
      </form>
    </Dialog>}
  </div>
}
