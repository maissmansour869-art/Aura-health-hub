import { useResource } from '../../shared/api/useResource'
import { useSession } from '../identity-tenant/session'

export type CatalogRole = { role_id: number; name: string }

// Fetch the administrative role catalog when an assignment form requires it.
export function useRoleCatalog(enabled: boolean) {
  const { request } = useSession()
  return useResource<CatalogRole[]>(request, enabled ? 'roles/' : null)
}

const facilityStaffRoles = new Set(['Doctor', 'Pharmacist', 'Insurance Reader'])

// Show only the creation roles allowed for the current administrator workspace.
export function assignableRoles(roles: CatalogRole[], createsTenantAdministrator: boolean) {
  return roles.filter(role => createsTenantAdministrator
    ? role.name === 'Tenant Administrator'
    : facilityStaffRoles.has(role.name))
}
