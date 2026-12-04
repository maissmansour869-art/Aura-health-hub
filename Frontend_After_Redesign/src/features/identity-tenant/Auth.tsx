import { useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { Eye, EyeOff, KeyRound, ShieldCheck } from 'lucide-react'
import { useNavigate } from 'react-router'
import { useTranslation } from 'react-i18next'
import { ApiError, apiRequest } from '../../shared/api/client'
import { Brand, Button, ErrorNotice, Field, LanguageButton, Notice, Panel } from '../../shared/ui'
import { useSession } from './session'
import type { Enrollment, Session } from './session'
import styles from './Auth.module.css'

// Provide the shared branded layout for authentication and workspace selection.
export function AuthFrame({ children, isLogin = false }: { children: ReactNode; isLogin?: boolean }) {
  const { t } = useTranslation()
  return <div className={styles.frame}>
    <header className={styles.header}><Brand /><LanguageButton /></header>
    <main id="main-content" className={styles.main}>
      <div className={styles.art}>
        <div className={styles.artBody}>
          <div className={styles.icon}><ShieldCheck aria-hidden="true" size={29} /></div>
          <p className={styles.kicker}>{t('identityAndAccess')}</p>
          <h2>{isLogin ? t('loginTitle').replaceAll('.', '') : t('loginTitle')}</h2>
          <p>{t('loginBody')}</p>
        </div>
      </div>
      <div className={styles.body}>{children}</div>
    </main>
  </div>
}

// Collect sign-in credentials and enter the returned session state.
export function Login() {
  const { t } = useTranslation()
  const { replace, expired } = useSession()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  const [visible, setVisible] = useState(false)

  // Submit the sign-in form and retain only the issued session.
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const data = new FormData(form)
    const body = { email: String(data.get('email')).trim(), password: String(data.get('password')) }
    setBusy(true)
    setError(undefined)
    try {
      const session = await apiRequest<Session>('auth/login/', { method: 'POST', body })
      form.reset()
      replace(session)
    } catch (problem) {
      setError(problem)
    } finally { setBusy(false) }
  }

  const PasswordIcon = visible ? EyeOff : Eye
  return <AuthFrame isLogin>
    <form className="stack" onSubmit={submit} aria-busy={busy}>
      <div className={styles.authHeading}><span><KeyRound aria-hidden="true" size={17} />{t('secure')}</span>
        <h1>{t('login')}</h1><p>{t('loginIntro')}</p></div>
      <Field id="login-email" label={t('email')}>
        <input id="login-email" name="email" type="email" autoComplete="username" required maxLength={254} dir="ltr" />
      </Field>
      <Field id="login-password" label={t('password')}>
        <div className={styles.password}>
          <input id="login-password" name="password" type={visible ? 'text' : 'password'} autoComplete="current-password" required maxLength={4096} dir="ltr" />
          <Button variant="ghost" aria-label={t(visible ? 'hide' : 'show')} aria-pressed={visible}
            onClick={() => setVisible(!visible)}><PasswordIcon aria-hidden="true" size={18} /></Button>
        </div>
      </Field>
      {expired && !error && <Notice>{t('error_SESSION_EXPIRED')}</Notice>}
      <ErrorNotice error={error} />
      <Button type="submit" disabled={busy}>{t(busy ? 'working' : 'login')}</Button>
    </form>
  </AuthFrame>
}

// Handle authenticator enrollment and verification against Django.
export function Mfa() {
  const { t } = useTranslation()
  const { session, replace, request } = useSession()
  const navigate = useNavigate()
  const [setup, setSetup] = useState(false)
  const [alreadyEnrolled, setAlreadyEnrolled] = useState(false)
  const [enrollment, setEnrollment] = useState<Enrollment>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  const active = session !== null && !session.mfa_required
  const canVerify = !active

  // Start explicit enrollment and retain its setup material in memory.
  async function enroll() {
    if (busy || !session) return
    setError(undefined)
    setAlreadyEnrolled(false)
    setBusy(true)
    try {
      const data = await request<Enrollment>('auth/mfa/enroll/', { method: 'POST', body: {} })
      setEnrollment(data)
      replace({ ...session, mfa_required: true })
      setSetup(false)
    } catch (problem) {
      if (problem instanceof ApiError && problem.code === 'ALREADY_EXISTS') {
        setSetup(false)
        setAlreadyEnrolled(true)
      } else setError(problem)
    } finally { setBusy(false) }
  }

  // Verify the TOTP code and replace the limited bearer token.
  async function verify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const code = String(new FormData(event.currentTarget).get('code'))
    setError(undefined)
    setBusy(true)
    try {
      const next = await request<Session>('auth/mfa/verify/', { method: 'POST', body: { code } })
      setEnrollment(undefined)
      replace(next)
      navigate('/workspaces', { replace: true })
    } catch (problem) { setError(problem) }
    finally { setBusy(false) }
  }

  // Revoke the session from the authentication flow.
  async function logout() {
    if (busy) return
    setBusy(true)
    try { await request<void>('auth/logout/', { method: 'POST', body: {} }); replace(null) }
    catch (problem) { setError(problem) }
    finally { setBusy(false) }
  }

  // Convert Arabic and Persian numerals to the ASCII digits required by the TOTP endpoint.
  function normalizeCode(input: HTMLInputElement) {
    input.value = input.value.replace(/[٠-٩۰-۹]/g, digit => String(digit.charCodeAt(0) & 15))
  }

  return <AuthFrame>
    <div className="stack">
      <div className={styles.authHeading}><span><ShieldCheck aria-hidden="true" size={18} />{t('secure')}</span>
        <h1>{t('mfa')}</h1>{canVerify && <p>{t('mfaIntro')}</p>}</div>
      {enrollment && <Panel title={t('mfaSetup')} description={t('mfaSetupIntro')}>
        <div className={styles.key}><strong>{t('key')}</strong><bdi>{enrollment.secret}</bdi></div>
      </Panel>}
      {canVerify && <form className="stack" onSubmit={verify} aria-busy={busy}>
        <Field id="otp" label={t('code')}>
          <input id="otp" name="code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required dir="ltr"
            onChange={event => normalizeCode(event.currentTarget)} />
        </Field>
        <Button type="submit" disabled={busy}>{t(busy ? 'working' : 'verify')}</Button>
      </form>}
      {alreadyEnrolled && <Notice>{t('mfaAlreadyEnrolled')}</Notice>}
      {!enrollment && !setup && !alreadyEnrolled && <Button variant="secondary" disabled={busy} onClick={() => setSetup(true)}>{t('firstMfaSetup')}</Button>}
      {setup && <div className="stack">
        <Notice>{t('setupConfirm')}</Notice>
        <div className="actions"><Button disabled={busy} onClick={() => void enroll()}>{t('enable')}</Button>
          <Button variant="ghost" disabled={busy} onClick={() => setSetup(false)}>{t('cancel')}</Button></div>
      </div>}
      <ErrorNotice error={error} />
      {active && <Button variant="secondary" onClick={() => navigate(-1)}>{t('back')}</Button>}
      <Button variant="ghost" disabled={busy} onClick={() => void logout()}>{t('logout')}</Button>
    </div>
  </AuthFrame>
}
