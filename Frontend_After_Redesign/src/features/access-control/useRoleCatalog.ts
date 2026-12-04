import { useResource } from '../../shared/api/useResource'
import { useSession } from '../identity-tenant/session'

export type CatalogRole = { role_id: number; name: string }

// Fetch the administrative role catalog when an assignment form requires it.
export function useRoleCatalog(enabled: boolean) {
  const { request } = useSession()
  return useResource<CatalogRole[]>(request, enabled ? 'roles/' : null)
}

// Filter the returned catalog by the account scope accepted by Django.
export function assignableRoles(roles: CatalogRole[], isSystemAccount: boolean) {
  return roles.filter(role => role.name !== 'Patient'
    && (role.name === 'System Administrator') === isSystemAccount)
}
