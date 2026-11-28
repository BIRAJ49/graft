import type { ReactNode } from 'react'
import { ApiError } from './api'

const labels: Record<string, string> = {
  applicable: 'Applicable',
  needs_review: 'Needs review',
  already_fixed: 'Already fixed',
  pending: 'Pending',
  unknown: 'Unknown',
  unaffected: 'Unaffected',
  draft: 'Draft',
  active: 'Active',
  retired: 'Retired',
}
export const short = (x?: string) =>
  x ? x.replace('sha256:', '').slice(0, 12) : '—'
export const fmt = (x: string) => new Date(x).toLocaleString()
export function Pill({ value }: { value: string }) {
  return (
    <span
      className={
        'pill ' +
        (['applicable', 'already_fixed', 'fixed', 'active'].includes(value)
          ? 'good'
          : ['needs_review', 'partial', 'regressed'].includes(value)
            ? 'warn'
            : 'neutral')
      }
    >
      {labels[value] ?? value.replaceAll('_', ' ')}
    </span>
  )
}
export function ErrorBox({
  error,
  retry,
}: {
  error: unknown
  retry?: () => void
}) {
  return (
    <div role="alert" className="error">
      <strong>
        {error instanceof Error ? error.message : 'Request failed'}
      </strong>
      {error instanceof ApiError && error.field && (
        <small>Field: {error.field}</small>
      )}
      {retry && (
        <button type="button" onClick={retry}>
          Retry
        </button>
      )}
    </div>
  )
}
export function Loading() {
  return (
    <div role="status" className="empty">
      Loading from Graft API…
    </div>
  )
}
export function PageHead({
  eyebrow,
  title,
  sub,
  children,
}: {
  eyebrow: string
  title: string
  sub: string
  children?: ReactNode
}) {
  return (
    <header className="pagehead">
      <div>
        <div className="eyebrow">{eyebrow}</div>
        <h1>{title}</h1>
        <p>{sub}</p>
      </div>
      <div>{children}</div>
    </header>
  )
}
