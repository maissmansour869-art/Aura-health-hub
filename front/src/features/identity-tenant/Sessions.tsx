import { useTranslation } from 'react-i18next'
import { RefreshCw } from 'lucide-react'
import { useResource } from '../../shared/api/useResource'
import { Button, DateTime, ErrorNotice, Loading, PageHeading, Panel, Table } from '../../shared/ui'
import { useSession } from './session'

type SessionTimes = { issued_at: string; last_activity_at: string; expires_at: string }

// Show active session timestamps reported by the authenticated endpoint.
export function Sessions() {
  const { t } = useTranslation()
  const { request } = useSession()
  const { data, error, loading, refresh } = useResource<SessionTimes[]>(request, 'auth/sessions/')

  return <div className="stack">
    <PageHeading title={t('sessions')} description={t('sessionHelp')} actions={
      <Button variant="secondary" disabled={loading} onClick={refresh}><RefreshCw size={17} aria-hidden="true" />{t('refresh')}</Button>
    } />
    <Panel>
      {loading && <Loading />}
      <ErrorNotice error={error} />
      {data && <Table label={t('sessions')} headings={[t('issued'), t('activity'), t('expires')]} rows={data.map(item => [
        <DateTime value={item.issued_at} />, <DateTime value={item.last_activity_at} />, <DateTime value={item.expires_at} />,
      ])} />}
    </Panel>
  </div>
}
