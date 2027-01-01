import { BadgeCheck, BookOpen, Building2, ClipboardList, FileText, HeartPulse, Merge, Pill, Search, ShieldCheck, Undo2, Users } from 'lucide-react'

export const shortcuts = {
  search: { label: 'search', description: 'searchHelp', icon: Search },
  'my-details': { label: 'myDetails', description: 'myDetailsHelp', icon: FileText },
  facilities: { label: 'tenants', description: 'tenantsHelp', icon: Building2 },
  staff: { label: 'accounts', description: 'accountsHelp', icon: Users },
  'tenant-administrators': { label: 'tenantAdministrators', description: 'tenantAdministratorsHelp', icon: Users },
  'patient-account': { label: 'patientAccount', description: 'patientAccountHelp', icon: BadgeCheck },
  audit: { label: 'audit', description: 'auditHelp', icon: ClipboardList },
  'reference-code-sets': { label: 'referenceCodeSets', description: 'referenceCodeSetsHelp', icon: BookOpen },
  'patient-merges': { label: 'mergePatients', description: 'mergePatientsHelp', icon: Merge },
  'reverse-merge': { label: 'reversePatientMerge', description: 'reversePatientMergeHelp', icon: Undo2 },
} as const

type Shortcut = keyof typeof shortcuts

export const workspaces = {
  doctor: { apiRole: 'Doctor', icon: HeartPulse, links: ['search'] },
  patient: { apiRole: 'Patient', icon: FileText, links: ['my-details'] },
  tenant: { apiRole: 'Tenant Administrator', icon: Building2, links: ['staff', 'patient-account', 'patient-merges', 'audit'] },
  system: { apiRole: 'System Administrator', icon: ShieldCheck, links: ['facilities', 'tenant-administrators', 'patient-account', 'audit', 'reference-code-sets', 'reverse-merge'] },
  pharmacist: { apiRole: 'Pharmacist', icon: Pill, links: [] },
  insurer: { apiRole: 'Insurance Reader', icon: BadgeCheck, links: [] },
} satisfies Record<string, { apiRole: string; icon: typeof HeartPulse; links: Shortcut[] }>

export type Workspace = keyof typeof workspaces
// Check that a URL segment names a supported workspace.
export function isWorkspace(value: string | undefined): value is Workspace {
  return value !== undefined && Object.hasOwn(workspaces, value)
}

// Map server-assigned roles to the supported workspace routes.
export function assignedWorkspaces(roles: readonly string[]): Workspace[] {
  return Object.keys(workspaces).filter((key): key is Workspace =>
    isWorkspace(key) && roles.includes(workspaces[key].apiRole))
}
