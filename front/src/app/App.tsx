import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useOutletContext, useParams } from 'react-router'
import { ChevronDown, ChevronRight, Clock3, LayoutGrid, LogOut, ShieldCheck, UserRound } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { AuthFrame, Login, Mfa } from '../features/identity-tenant/Auth'
import { Accounts, Facilities, PatientAccount } from '../features/identity-tenant/Administration'
import { Sessions } from '../features/identity-tenant/Sessions'
import { useSession } from '../features/identity-tenant/session'
import { Audit } from '../features/audit/Audit'
import { ReferenceCodes } from '../features/clinical-record/ReferenceCodes'
import { PatientMerge } from '../features/patient-management/PatientMerge'
import { PatientMergeReversal } from '../features/patient-management/PatientMergeReversal'
import { MyPatientDetails, PatientDetails, PatientSearch, RegisterPatient } from '../features/patient-management/Patients'
import { Brand, Button, ErrorNotice, LanguageButton, Loading, Notice, PageHeading } from '../shared/ui'
import { assignedWorkspaces, isWorkspace, shortcuts, workspaces } from './workspaces'
import type { Workspace } from './workspaces'
import styles from './App.module.css'

// Admit authenticated sessions after the server has resolved the current identity.
function RequireActive({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  const { session, identity } = useSession()
  if (!session) return <Navigate to="/login" replace />
  if (session.mfa_required) return <Navigate to="/mfa" replace />
  if (!identity.data) return <AuthFrame><div className="stack">
    {identity.loading ? <Loading /> : <><ErrorNotice error={identity.error} />
      <Button variant="secondary" onClick={identity.refresh}>{t('retry')}</Button></>}
    <SignOut />
  </div></AuthFrame>
  return children
}

// Route single-role accounts automatically and list only assigned options for multi-role accounts.
function WorkspacePicker() {
  const { t } = useTranslation()
  const { identity } = useSession()
  const options = assignedWorkspaces(identity.data?.roles ?? [])
  if (options.length === 1) return <Navigate to={'/workspace/' + options[0]} replace />
  return <AuthFrame>
    <div className="stack">
      <PageHeading title={t('choose')} description={options.length > 1 ? t('chooseHelp') : undefined} />
      {!options.length && <Notice kind="error">{t('noWorkspace')}</Notice>}
      <div className={styles.pickGrid}>
        {options.map(role => {
          const Icon = workspaces[role].icon
          return <Link className={styles.pick} key={role} to={'/workspace/' + role}>
            <Icon size={23} aria-hidden="true" /><strong>{t(role)}</strong>
          </Link>
        })}
      </div>
      <SignOut />
    </div>
  </AuthFrame>
}

// Render sign-out and preserve the session if revocation fails.
function SignOut() {
  const { t } = useTranslation()
  const { request, replace } = useSession()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  // Revoke the current bearer session through Django.
  async function logout() {
    if (busy) return
    setBusy(true)
    setError(undefined)
    try { await request<void>('auth/logout/', { method: 'POST', body: {} }); replace(null) }
    catch (problem) { setError(problem) }
    finally { setBusy(false) }
  }
  return <><Button variant="ghost" disabled={busy} onClick={() => void logout()}>
    <LogOut aria-hidden="true" size={17} />{t('logout')}</Button><ErrorNotice error={error} /></>
}

// Expose account operations independently of the dashboard.
function AccountMenu({ base }: { base: string }) {
  const { t } = useTranslation()
  const { identity } = useSession()
  const menu = useRef<HTMLDetailsElement>(null)
  // Close the account menu when navigation begins.
  const close = () => { if (menu.current) menu.current.open = false }
  return <details className={styles.account} ref={menu} onKeyDown={event => {
    if (event.key === 'Escape' && menu.current?.open) {
      close()
      menu.current.querySelector('summary')?.focus()
    }
  }}>
    <summary className="button button-secondary"><UserRound size={17} aria-hidden="true" /><span>{t('account')}</span><ChevronDown size={15} aria-hidden="true" /></summary>
    <div className={styles.accountSheet}>
      <Link to={base + '/account/sessions'} onClick={close}><Clock3 size={17} aria-hidden="true" />{t('sessions')}</Link>
      <Link to="/mfa" onClick={close}><ShieldCheck size={17} aria-hidden="true" />{t('mfaSetup')}</Link>
      {assignedWorkspaces(identity.data?.roles ?? []).length > 1 &&
        <Link to="/workspaces" onClick={close}><LayoutGrid size={17} aria-hidden="true" />{t('changeWorkspace')}</Link>}
      <SignOut />
    </div>
  </details>
}

// Render the elected workspace and its navigation rail.
function WorkspaceShell() {
  const { t } = useTranslation()
  const { identity } = useSession()
  const { role } = useParams()
  const { pathname } = useLocation()
  const main = useRef<HTMLElement>(null)
  useEffect(() => { main.current?.focus({ preventScroll: true }) }, [pathname])
  if (!isWorkspace(role) || !identity.data?.roles.includes(workspaces[role].apiRole)) {
    return <Navigate to="/workspaces" replace />
  }
  const base = '/workspace/' + role
  const current = workspaces[role]
  return <div className={styles.shell}>
    <header className={styles.header}><Link className={styles.brandLink} to={base} aria-label="AURA Health Hub"><Brand /></Link>
      <div className="actions"><LanguageButton /><AccountMenu base={base} /></div></header>
    <aside className={styles.sidebar}>
      <div className={styles.roleName}><current.icon size={20} aria-hidden="true" /><span>{t(role)}</span></div>
      <nav aria-label={t('nav')}>
        <NavLink end to={base}><LayoutGrid size={18} aria-hidden="true" />{t('overview')}</NavLink>
        {(current.links as Array<keyof typeof shortcuts>).map(key => {
          const item = shortcuts[key]
          return <NavLink key={key} to={base + '/' + key}><item.icon size={18} aria-hidden="true" />{t(item.label)}</NavLink>
        })}
      </nav>
    </aside>
    <main id="main-content" className={styles.content} ref={main} tabIndex={-1}>
      <Outlet context={role} />
    </main>
  </div>
}

// Summarize operations for the selected workspace.
function Dashboard() {
  const { t } = useTranslation()
  const role = useOutletContext<Workspace>()
  const data = workspaces[role]
  const links = (data.links as Array<keyof typeof shortcuts>).filter(key => role !== 'doctor' || key !== 'search')
  const base = '/workspace/' + role
  return <div className={'stack ' + styles.dashboard}>
    <section className={styles.hero}>
      <div><p>{t('identityAndAccess')}</p><h1>{t(role)}</h1><p>{t(role + 'Intro')}</p></div>
      <span className={styles.heroIcon}><data.icon size={34} aria-hidden="true" /></span>
    </section>
    {role === 'doctor' && <PatientSearch embedded />}
    {links.length > 0 && <div className={styles.tiles}>{links.map(key => {
      const item = shortcuts[key]
      return <Link className={styles.tile} key={key} to={base + '/' + key}>
        <span><item.icon aria-hidden="true" size={22} /></span>
        <div><h2>{t(item.label)}</h2><p>{t(item.description)}</p></div>
        <ChevronRight className={styles.tileArrow} size={19} aria-hidden="true" />
      </Link>
    })}</div>}
  </div>
}

// Keep routes in their documented workspace while the server authorizes operations.
function Feature({ workspaces: allowed, children }: { workspaces: Workspace[]; children: ReactNode }) {
  const role = useOutletContext<Workspace>()
  return allowed.includes(role) ? children : <Navigate to={'/workspace/' + role} replace />
}

// Configure public, MFA, and authenticated application routes.
export function App() {
  const { t } = useTranslation()
  const { session } = useSession()
  return <>
    <a className="skip" href="#main-content">{t('skip')}</a>
    <Routes>
      <Route path="/login" element={!session ? <Login /> : <Navigate to={session.mfa_required ? '/mfa' : '/workspaces'} replace />} />
      <Route path="/mfa" element={session ? <Mfa /> : <Navigate to="/login" replace />} />
      <Route path="/workspaces" element={<RequireActive><WorkspacePicker /></RequireActive>} />
      <Route path="/workspace/:role" element={<RequireActive><WorkspaceShell /></RequireActive>}>
        <Route index element={<Dashboard />} />
        <Route path="search" element={<Feature workspaces={['doctor']}><PatientSearch /></Feature>} />
        <Route path="register" element={<Feature workspaces={['doctor']}><RegisterPatient /></Feature>} />
        <Route path="patients/:uuid" element={<Feature workspaces={['doctor']}><PatientDetails /></Feature>} />
        <Route path="my-details" element={<Feature workspaces={['patient']}><MyPatientDetails /></Feature>} />
        <Route path="facilities" element={<Feature workspaces={['system']}><Facilities /></Feature>} />
        <Route path="reference-code-sets" element={<Feature workspaces={['system']}><ReferenceCodes /></Feature>} />
        <Route path="staff" element={<Feature workspaces={['tenant']}><Accounts /></Feature>} />
        <Route path="tenant-administrators" element={<Feature workspaces={['system']}><Accounts /></Feature>} />
        <Route path="patient-account" element={<Feature workspaces={['tenant', 'system']}><PatientAccount /></Feature>} />
        <Route path="patient-merges" element={<Feature workspaces={['tenant']}><PatientMerge /></Feature>} />
        <Route path="reverse-merge" element={<Feature workspaces={['system']}><PatientMergeReversal /></Feature>} />
        <Route path="audit" element={<Feature workspaces={['tenant', 'system']}><Audit /></Feature>} />
        <Route path="account/sessions" element={<Sessions />} />
      </Route>
      <Route path="*" element={<Navigate to="/login" replace />} />
    </Routes>
  </>
}
