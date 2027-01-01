import { useState } from 'react'
import type { FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isPublicUuid } from '../../shared/api/client'
import { useMutation } from '../../shared/api/useMutation'
import { Button, DateTime, Dialog, ErrorNotice, Field, Notice, PageHeading, Panel, Status } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'
import type { MergeReceipt } from './PatientMerge'

type Reversal = { reference: string; reason: string }

export function PatientMergeReversal() {
  const { t } = useTranslation()
  const { request } = useSession()
  const mutation = useMutation(request)
  const [review, setReview] = useState<Reversal>()
  const [submitted, setSubmitted] = useState<Reversal>()
  const [receipt, setReceipt] = useState<MergeReceipt>()
  const [issue, setIssue] = useState('')

  function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const reference = String(data.get('reference')).trim().toLowerCase()
    const reason = String(data.get('reason')).trim()
    if (!isPublicUuid(reference) || !reason) {
      setIssue(isPublicUuid(reference) ? 'error_VALIDATION_FAILED' : 'invalidMergeReference')
      return
    }
    setIssue('')
    setReview({ reference, reason })
  }

  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!review) return
    setSubmitted(review)
    void mutation.save<MergeReceipt>(`patient-merges/${review.reference}/reverse/`, 'POST', { reason: review.reason }, result => {
      setReceipt(result)
      setReview(undefined)
    })
  }

  function closeReview() {
    if (!mutation.busy) setReview(undefined)
  }

  return <div className="stack">
    <PageHeading title={t('reversePatientMerge')} description={t('reversePatientMergeHelp')} />
    {receipt ? <Panel title={t('reversalReceipt')}>
      <div className="stack">
        <Notice kind="success">{t('mergeReversed')}</Notice>
        <dl className="detail-list">
          <dt>{t('mergeReference')}</dt><dd><bdi>{receipt.uuid}</bdi></dd>
          <dt>{t('originalMergeSource')}</dt><dd><bdi>{receipt.source_public_uuid}</bdi></dd>
          <dt>{t('originalMergeTarget')}</dt><dd><bdi>{receipt.target_public_uuid}</bdi></dd>
          <dt>{t('status')}</dt><dd><Status value={receipt.status} /></dd>
          {receipt.reversed_at && <><dt>{t('reversedAt')}</dt><dd><DateTime value={receipt.reversed_at} /></dd></>}
        </dl>
        <div><Button variant="secondary" onClick={() => setReceipt(undefined)}>{t('startAnotherReversal')}</Button></div>
      </div>
    </Panel> : <Panel>
      <form className="stack" onSubmit={prepare} onChange={() => setIssue('')}>
        <Field id="reversal-reference" label={t('mergeReference')}>
          <input id="reversal-reference" name="reference" required autoComplete="off" dir="ltr" />
        </Field>
        <Field id="reversal-reason" label={t('reversalReason')}>
          <textarea id="reversal-reason" name="reason" required maxLength={4000} dir="auto" />
        </Field>
        {issue && <Notice kind="error">{t(issue)}</Notice>}
        <div><Button type="submit">{t('reviewReversal')}</Button></div>
      </form>
    </Panel>}
    {review && <Dialog title={t('reviewReversal')} onClose={closeReview} blockCloseWhileBusy>
      <form className="stack" onSubmit={confirm} aria-busy={mutation.busy}>
        <Notice>{t('confirmReversalHelp')}</Notice>
        <dl className="detail-list">
          <dt>{t('mergeReference')}</dt><dd><bdi>{review.reference}</bdi></dd>
          <dt>{t('reversalReason')}</dt><dd><bdi>{review.reason}</bdi></dd>
        </dl>
        {submitted?.reference === review.reference && submitted.reason === review.reason && <ErrorNotice error={mutation.error} />}
        <div className="actions">
          <Button type="submit" disabled={mutation.busy}>{t(mutation.busy ? 'working' : 'confirmReversal')}</Button>
          <Button variant="secondary" disabled={mutation.busy} onClick={closeReview}>{t('cancel')}</Button>
        </div>
      </form>
    </Dialog>}
  </div>
}
