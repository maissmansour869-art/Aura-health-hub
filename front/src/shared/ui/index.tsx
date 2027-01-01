import { useEffect, useRef } from 'react'
import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { Activity, CircleAlert, Languages, LoaderCircle, ShieldCheck } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { ApiError } from '../api/client'

// Display the AURA brand mark and its localized descriptor.
export function Brand() {
  const { t } = useTranslation()
  return <div className="brand">
    <span className="brand-mark"><Activity aria-hidden="true" size={23} /></span>
    <span><strong dir="ltr">AURA HEALTH HUB</strong><small>{t('brand')}</small></span>
  </div>
}

// Render a native button using the shared visual variants.
export function Button({ variant = 'primary', className = '', type = 'button', ...props }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'ghost' | 'danger' }) {
  return <button type={type} className={('button button-' + variant + ' ' + className).trim()} {...props} />
}

// Switch between Arabic and English and refresh the reading direction.
export function LanguageButton() {
  const { t, i18n } = useTranslation()
  const next = i18n.language === 'ar' ? 'en' : 'ar'
  return <Button variant="secondary" lang={next} onClick={() => void i18n.changeLanguage(next)}>
    <Languages aria-hidden="true" size={17} /><bdi>{t('language')}</bdi>
  </Button>
}

// Associate a visible label with a form control.
export function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return <div className="field"><label htmlFor={id}>{label}</label>{children}</div>
}

// Group related content in the shared surface style.
export function Panel({ title, description, children }: { title?: string; description?: string; children: ReactNode }) {
  return <section className="panel">
    {title && <h2><bdi>{title}</bdi></h2>}
    {description && <p className="muted">{description}</p>}
    {children}
  </section>
}

// Introduce a page with its main heading and optional actions.
export function PageHeading({ title, description, actions }: { title: string; description?: string; actions?: ReactNode }) {
  return <header className="page-heading">
    <div><h1>{title}</h1>{description && <p>{description}</p>}</div>
    {actions && <div className="actions">{actions}</div>}
  </header>
}

// Display feedback with an accessible status or alert role.
export function Notice({ children, kind = 'info' }: { children: ReactNode; kind?: 'info' | 'error' | 'success' }) {
  const Icon = kind === 'success' ? ShieldCheck : CircleAlert
  return <div className={'notice notice-' + kind} role={kind === 'error' ? 'alert' : 'status'}>
    <Icon size={18} aria-hidden="true" /><div>{children}</div>
  </div>
}

// Translate API errors while retaining safe support details.
export function ErrorNotice({ error }: { error: unknown }) {
  const { t } = useTranslation()
  if (!error) return null
  if (!(error instanceof ApiError)) return <Notice kind="error">{t('error_UNKNOWN')}</Notice>
  const names = error.code === 'VALIDATION_FAILED'
    ? error.details.flatMap(item => typeof item === 'string' ? [item] :
      item && typeof item === 'object' && 'field' in item && typeof item.field === 'string' ? [item.field] : [])
    : []
  return <Notice kind="error">
    <strong>{t('error_' + error.code, { defaultValue: t('error_REQUEST_FAILED') })}</strong>
    {names.length > 0 && <p>{t('validationFields')} · <bdi>{names.join(', ')}</bdi></p>}
    {error.retryAfter !== undefined && <p>{t('wait', { seconds: error.retryAfter })}</p>}
    {error.requestId && <small>{t('requestId')} <bdi>{error.requestId}</bdi></small>}
  </Notice>
}

// Announce that a request is loading.
export function Loading() {
  const { t } = useTranslation()
  return <p className="loading" role="status"><LoaderCircle aria-hidden="true" size={18} />{t('loading')}</p>
}

// Render a labeled and keyboard-scrollable data table.
export function Table({ headings, rows, label }: { headings: string[]; rows: ReactNode[][]; label: string }) {
  const { t } = useTranslation()
  if (!rows.length) return <p className="empty" role="status">{t('noRows')}</p>
  return <div className="table-scroll" tabIndex={0} role="region" aria-label={label}>
    <table><caption className="sr">{label}</caption>
      <thead><tr>{headings.map(heading => <th scope="col" key={heading}>{heading}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
    </table>
  </div>
}

// Present an API status as a localized pill.
export function Status({ value }: { value: string }) {
  const { t } = useTranslation()
  return <span className={'status status-' + value.toLowerCase()}>{t(value, { defaultValue: value })}</span>
}

// Format a date or datetime without changing the saved value.
export function DateTime({ value, dateOnly = false }: { value: string; dateOnly?: boolean }) {
  const { i18n } = useTranslation()
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return <bdi>{value}</bdi>
  const options: Intl.DateTimeFormatOptions = dateOnly
    ? { dateStyle: 'medium', timeZone: 'UTC', calendar: 'gregory' }
    : { dateStyle: 'medium', timeStyle: 'short', calendar: 'gregory' }
  return <time dateTime={value}><bdi>{new Intl.DateTimeFormat(i18n.language, options).format(date)}</bdi></time>
}

// Provide a modal form or confirmation with native focus handling.
export function Dialog({ title, children, onClose, blockCloseWhileBusy = false }: {
  title: string; children: ReactNode; onClose: () => void; blockCloseWhileBusy?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const { t } = useTranslation()
  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => { if (dialog?.open) dialog.close() }
  }, [])
  function close() {
    if (!blockCloseWhileBusy || !ref.current?.querySelector('form[aria-busy="true"]')) onClose()
  }
  return <dialog ref={ref} aria-labelledby="dialog-title" onCancel={event => { event.preventDefault(); close() }}>
    <div className="dialog-heading"><h2 id="dialog-title">{title}</h2>
      <Button variant="ghost" onClick={close}>{t('close')}</Button></div>
    {children}
  </dialog>
}
