import type { components, paths } from './api.generated'
export type Schema<K extends keyof components['schemas']> =
  components['schemas'][K]
export type Session = Schema<'Session'>
export type Fixture =
  | 'owner'
  | 'admin'
  | 'maintainer'
  | 'viewer'
  | 'other-owner'
  | 'other-admin'
  | 'shared-admin'
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public field?: string,
  ) {
    super(message)
  }
}
export class NetworkError extends Error {}
type GetPath = {
  [P in keyof paths]: paths[P] extends { get: object } ? P : never
}[keyof paths]
type GetResult<P extends GetPath> = paths[P] extends {
  get: { responses: { 200: { content: { 'application/json': infer R } } } }
}
  ? R
  : never
let session: Session | undefined
let sessionGeneration = 0
async function request<T>(url: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(url, {
      ...init,
      credentials: 'same-origin',
      cache: 'no-store',
    })
  } catch {
    throw new NetworkError('Connection interrupted. Retry the same submission.')
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(
      response.status,
      body.code ?? 'http_error',
      body.message ?? 'Request failed',
      body.field,
    )
  }
  try {
    return (await response.json()) as T
  } catch {
    throw new NetworkError(
      'The response was incomplete. Retry the same submission.',
    )
  }
}
export function get<P extends GetPath>(
  path: P,
  params: Record<string, string | number> = {},
  query: Record<string, string | number> = {},
): Promise<GetResult<P>> {
  const url = path.replace(/\{([^}]+)\}/g, (_, k) =>
    encodeURIComponent(String(params[k])),
  )
  const search = new URLSearchParams(
    Object.entries(query).map(([k, v]) => [k, String(v)]),
  )
  return request(url + (search.size ? '?' + search : ''))
}
export async function allPages<T>(
  load: (cursor?: string) => Promise<{ items: T[]; next_cursor?: string }>,
): Promise<T[]> {
  const items: T[] = []
  const seen = new Set<string>()
  let cursor: string | undefined
  do {
    const page = await load(cursor)
    items.push(...page.items)
    cursor = page.next_cursor
    if (cursor) {
      if (seen.has(cursor)) throw new Error('Pagination loop')
      seen.add(cursor)
    }
  } while (cursor)
  return items
}
export const paged = (cursor?: string): Record<string, string | number> =>
  cursor ? { limit: 100, cursor } : { limit: 100 }
export async function readSession() {
  const generation = sessionGeneration
  const current = await get('/v1/session')
  if (generation === sessionGeneration) session = current
  return current
}
export async function signIn(fixture: Fixture) {
  const generation = ++sessionGeneration
  session = undefined
  const current = await request<Session>('/dev/session', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ fixture }),
  })
  if (generation !== sessionGeneration)
    throw new ApiError(409, 'session_changed', 'Sign in again to continue.')
  session = current
  return current
}
export type Submission<T> = { key: string; body: T; csrfToken?: string }
export function submission<T>(body: T): Submission<T> {
  return {
    key: crypto.randomUUID(),
    body: structuredClone(body),
    csrfToken: session?.csrf_token,
  }
}
export async function command<R, T>(
  url: string,
  method: 'POST' | 'PATCH' | 'PUT',
  item: Submission<T>,
): Promise<R> {
  const current = session ?? (await readSession())
  if (!item.csrfToken || item.csrfToken !== current.csrf_token) {
    throw new ApiError(
      409,
      'session_changed',
      'The session changed. Start a new submission.',
    )
  }
  return request<R>(url, {
    method,
    headers: {
      'Content-Type': 'application/json',
      'X-CSRF-Token': item.csrfToken,
      'Idempotency-Key': item.key,
    },
    body: JSON.stringify(item.body),
  })
}
export function sameOriginDownload(url: string, origin: string) {
  try {
    const link = new URL(url, origin)
    return link.origin === origin &&
      ['/dev/preview-download/', '/dev/attempt-download/', '/dev/assessment-download/', '/v1/evidence/downloads/']
        .some((prefix) => link.pathname.startsWith(prefix))
      ? link.href
      : undefined
  } catch {
    return undefined
  }
}
export function retryable(error: unknown) {
  return (
    error instanceof NetworkError ||
    (error instanceof ApiError && [429, 502, 503, 504].includes(error.status))
  )
}
export const api = {
  campaigns: () =>
    allPages<Schema<'CampaignSummary'>>((c) =>
      get('/v1/campaigns', {}, paged(c)),
    ),
  repositories: () =>
    allPages<Schema<'Repository'>>((c) =>
      get('/v1/repositories', {}, paged(c)),
    ),
  workloads: (state: 'all' | 'active' = 'all') =>
    allPages<Schema<'Workload'>>((c) =>
      get('/v1/workloads', {}, { ...paged(c), state }),
    ),
  profiles: (repo: number) =>
    allPages<Schema<'BuildProfile'>>((c) =>
      get('/v1/repositories/{repo}/build-profiles', { repo }, paged(c)),
    ),
  targets: (id: string) =>
    allPages<Schema<'Target'>>((c) =>
      get('/v1/campaigns/{id}/targets', { id }, paged(c)),
    ),
  create: (s: Submission<Schema<'CreateCampaign'>>) =>
    command<Schema<'Campaign'>, Schema<'CreateCampaign'>>(
      '/v1/campaigns',
      'POST',
      s,
    ),
  update: (id: string, s: Submission<Schema<'UpdateDraft'>>) =>
    command<Schema<'Campaign'>, Schema<'UpdateDraft'>>(
      '/v1/campaigns/' + encodeURIComponent(id),
      'PATCH',
      s,
    ),
}

export async function tenantChoices(){return get('/v1/session/tenants')}
export async function selectTenant(tenant_id:string){
 const choices=await tenantChoices()
 const generation=++sessionGeneration
 session=undefined
 const result=await request<Session>('/v1/session/tenant',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':choices.csrf_token},body:JSON.stringify({tenant_id})})
 if(generation!==sessionGeneration)throw new Error('Session changed')
 session=result;return result
}
export async function logout(){
 const choices=await tenantChoices()
 await request<Schema<'OutcomeReceipt'>>('/v1/auth/logout',{method:'POST',headers:{'X-CSRF-Token':choices.csrf_token}})
 session=undefined;sessionGeneration++
}
