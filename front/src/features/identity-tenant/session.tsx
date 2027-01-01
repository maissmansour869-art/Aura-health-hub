import { createContext, useCallback, useContext, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ApiError, apiRequest } from '../../shared/api/client'
import type { ApiRequest, RequestOptions } from '../../shared/api/client'
import { useResource } from '../../shared/api/useResource'

export type Session = { token: string; mfa_required: boolean; expires_at: string }
export type Enrollment = { secret: string; provisioning_uri: string }
type CurrentUser = {
  public_uuid: string
  full_name: string | null
  tenant_uuid: string | null
  tenant_name: string | null
  tenant_type: string | null
  patient_uuid: string | null
  roles: string[]
}
type SessionState = {
  session: Session | null
  expired: boolean
  request: ApiRequest
  replace: (value: Session | null) => void
  identity: ReturnType<typeof useResource<CurrentUser>>
}

const SessionContext = createContext<SessionState | null>(null)

// Provide the memory-only session and authenticated requests to the application.
export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null)
  const [expired, setExpired] = useState(false)
  const tokenRef = useRef<string | undefined>(undefined)
  // Replace the token and session state together.
  const replace = useCallback((next: Session | null) => {
    tokenRef.current = next?.token
    setSession(next)
    setExpired(false)
  }, [])

  const token = session?.token
  // Send requests with the current token and clear invalidated sessions.
  const request = useCallback(async <T,>(path: string, options?: RequestOptions) => {
    try {
      return await apiRequest<T>(path, options, token)
    } catch (error) {
      if (token && tokenRef.current === token && error instanceof ApiError
          && ['TOKEN_INVALID', 'SESSION_EXPIRED'].includes(error.code)) {
        replace(null)
        setExpired(true)
      }
      throw error
    }
  }, [replace, token])

  const identity = useResource<CurrentUser>(request, session && !session.mfa_required ? 'auth/me/' : null)
  return <SessionContext.Provider value={{ session, expired, request, replace, identity }}>{children}</SessionContext.Provider>
}

// Access the current application session and its request functions.
export function useSession() {
  const value = useContext(SessionContext)
  if (!value) throw new Error('SessionProvider is required')
  return value
}
