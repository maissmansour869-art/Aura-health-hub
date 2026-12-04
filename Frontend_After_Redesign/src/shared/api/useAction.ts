import { useRef, useState } from 'react'

// Track one asynchronous form action and its error state.
export function useAction() {
  const pending = useRef(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()

  // Run one action at a time and capture its failure for the form.
  async function run(action: () => Promise<void>) {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError(undefined)
    try { await action() }
    catch (problem) { setError(problem) }
    finally { pending.current = false; setBusy(false) }
  }

  return { busy, error, run }
}
