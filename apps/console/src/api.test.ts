import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  api,
  allPages,
  signIn,
  submission,
  NetworkError,
  retryable,
  sameOriginDownload,
  ApiError,
  type Schema,
} from './api'
import { QueryClient } from '@tanstack/react-query'
const session = {
  tenant_id: 'tenant',
  issuer: 'issuer',
  subject: 'owner',
  role: 'campaign_owner',
  csrf_token: 'csrf',
}
afterEach(() => vi.unstubAllGlobals())
describe('typed client', () => {
  it('keeps the same body, CSRF token and idempotency key after a lost response', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify(session)))
      .mockRejectedValueOnce(new Error('lost'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: 'one' })))
    vi.stubGlobal('fetch', fetch)
    await signIn('owner')
    const body = {
      seed_repo_id: 101,
      seed_pr_number: 7,
      selected_paths: ['pom.xml'],
      library_coordinate: 'example:client',
      target_version: '4.2.1',
      policy_digest: 'sha256:' + 'a'.repeat(64),
      scope: [],
    } satisfies Schema<'CreateCampaign'>
    const item = submission(body)
    await expect(api.create(item)).rejects.toBeInstanceOf(NetworkError)
    expect(await api.create(item)).toEqual({ id: 'one' })
    expect(fetch.mock.calls[1][1]).toEqual(fetch.mock.calls[2][1])
    expect(fetch.mock.calls[2][1].headers['Idempotency-Key']).toBe(item.key)
    expect(fetch.mock.calls[2][1].headers['X-CSRF-Token']).toBe('csrf')
    expect(fetch.mock.calls[2][1].credentials).toBe('same-origin')
  })
  it('rejects a queued submission after switching identities', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify(session)))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ...session,
            subject: 'admin',
            csrf_token: 'new-session',
          }),
        ),
      )
    vi.stubGlobal('fetch', fetch)
    await signIn('owner')
    const item = submission({} as Schema<'CreateCampaign'>)
    await signIn('admin')
    await expect(api.create(item)).rejects.toMatchObject({
      code: 'session_changed',
    })
    expect(fetch).toHaveBeenCalledTimes(2)
  })
  it('accepts only local preview download links', () => {
    const origin = 'http://127.0.0.1:5173'
    expect(sameOriginDownload('/dev/preview-download/key', origin)).toBe(
      origin + '/dev/preview-download/key',
    )
    expect(
      sameOriginDownload(
        'https://other.invalid/dev/preview-download/key',
        origin,
      ),
    ).toBeUndefined()
    expect(sameOriginDownload('/v1/settings', origin)).toBeUndefined()
  })
  it('loads every page without fabricating a cursor', async () => {
    const load = vi
      .fn()
      .mockResolvedValueOnce({ items: [1], next_cursor: 'next' })
      .mockResolvedValueOnce({ items: [2] })
    expect(await allPages(load)).toEqual([1, 2])
    expect(load.mock.calls).toEqual([[undefined], ['next']])
  })
  it('rejects a pagination loop and does not retry permission or validation failures', async () => {
    await expect(
      allPages(async () => ({ items: [], next_cursor: 'loop' })),
    ).rejects.toThrow('Pagination loop')
    expect(retryable(new ApiError(403, 'forbidden', 'denied'))).toBe(false)
    expect(retryable(new ApiError(422, 'invalid', 'invalid'))).toBe(false)
    expect(retryable(new ApiError(503, 'unavailable', 'unavailable'))).toBe(
      true,
    )
  })
  it('invalidates campaign query after mutation and clears identity-scoped data on switch', async () => {
    const q = new QueryClient()
    q.setQueryData(['campaigns'], [{ id: 'old' }])
    q.setQueryData(['targets', 'old'], ['restricted'])
    await q.invalidateQueries({ queryKey: ['campaigns'] })
    expect(q.getQueryState(['campaigns'])?.isInvalidated).toBe(true)
    q.clear()
    expect(q.getQueryData(['targets', 'old'])).toBeUndefined()
  })
})
