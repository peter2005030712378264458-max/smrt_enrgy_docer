import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { getDashboardSummary } from '../../dashboard/api/dashboardApi.js'
import { getCorrelationMatrix } from '../../analytics/api/analyticsApi.js'
import { aggregationRequest, getSourceTables } from '../../aggregation/api/aggregationApi.js'
import { previewNotifications } from '../../notifications/api/notificationsApi.js'
import { setAccessToken, getAccessToken } from '../model/authStore.js'

const reply = (status, data = {}) => ({ status, ok: status === 200, json: async () => data })

beforeEach(() => {
  setAccessToken('old')
  vi.stubGlobal('fetch', vi.fn())
})
afterEach(() => vi.unstubAllGlobals())

it('shares refresh across clients, retries once and preserves POST body and credentials', async () => {
  fetch.mockImplementation(async (url, opts) => {
    if (url === '/api/auth/refresh/') return reply(200, { access: 'new' })
    expect(opts.credentials).toBe('include')
    const headers = new Headers(opts.headers)
    expect(headers.has('X-Internal-Token')).toBe(false)
    return reply(headers.get('Authorization') === 'Bearer new' ? 200 : 401)
  })
  await Promise.all([getDashboardSummary({ data_name: 'A B' }), getCorrelationMatrix({ meters: [1] }),
    aggregationRequest('jobs?compact=1'), getSourceTables('a & b'), previewNotifications({})])
  expect(fetch).toHaveBeenCalledTimes(11)
  const calls = url => fetch.mock.calls.filter(([path]) => path === url)
  expect(calls('/api/auth/refresh/')).toHaveLength(1)
  for (const url of ['/api/consumption/dashboard/summary/?data_name=A+B', '/api/aggregation/jobs/?compact=1',
    '/api/aggregation/tables/?connection=a%20%26%20b', '/api/notifications/preview/']) expect(calls(url)).toHaveLength(2)
  const posts = calls('/api/consumption/analytics/correlation-matrix/')
  expect(posts).toHaveLength(2)
  for (const [, opts] of posts) expect(opts).toMatchObject({ method: 'POST', body: '{"meters":[1]}' })
  expect(getAccessToken()).toBe('new')
})

it('preserves endpoint errors and stops on a failed refresh or forbidden response', async () => {
  fetch.mockResolvedValueOnce(reply(401, { detail: 'expired' })).mockResolvedValueOnce(reply(403))
  await expect(getDashboardSummary({})).rejects.toThrow('expired')
  expect(getAccessToken()).toBeNull()
  fetch.mockResolvedValueOnce(reply(403, { detail: 'denied' }))
  await expect(aggregationRequest('profiles')).rejects.toThrow('denied')
  expect(fetch).toHaveBeenCalledTimes(3)
})

it('does not replay aborted requests or a second 401', async () => {
  const { signal } = new AbortController()
  fetch.mockRejectedValueOnce(new DOMException('cancelled', 'AbortError'))
  await expect(getCorrelationMatrix({}, signal)).rejects.toMatchObject({ name: 'AbortError' })
  expect(fetch.mock.calls[0][1].signal).toBe(signal)
  fetch.mockResolvedValueOnce(reply(401)).mockResolvedValueOnce(reply(200, { access: 'new' }))
    .mockResolvedValueOnce(reply(401, { detail: 'expired' }))
  await expect(previewNotifications({})).rejects.toThrow('expired')
  expect(fetch).toHaveBeenCalledTimes(4)
})
