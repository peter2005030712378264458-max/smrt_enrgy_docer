import { refreshAccessToken } from '../../auth/api/authClient.js'
import { clearAccessToken, getAccessToken } from '../../auth/model/authStore.js'
import { buildApiUrl } from '../../../shared/api/config.js'

const ANALYTICS_API_BASE = '/consumption/analytics'

function buildQuery(params = {}) {
  const query = new URLSearchParams()

  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '' || value === 'all') {
      return
    }

    query.set(key, value)
  })

  const queryString = query.toString()
  return queryString ? `?${queryString}` : ''
}

async function analyticsRequest(path, options = {}, retry = true) {
  const headers = new Headers(options.headers ?? {})
  const accessToken = getAccessToken()

  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`)
  }

  const response = await fetch(buildApiUrl(`${ANALYTICS_API_BASE}${path}`), {
    ...options,
    headers,
    credentials: 'include',
  })

  if (response.status !== 401 || !retry) {
    return response
  }

  try {
    await refreshAccessToken()
  } catch {
    clearAccessToken()
    return response
  }

  return analyticsRequest(path, options, false)
}

async function getJson(path, options) {
  const response = await analyticsRequest(path, options)
  const data = await response.json().catch(() => ({}))

  if (!response.ok) {
    throw new Error(data.detail ?? data.error ?? 'Не удалось выполнить аналитический расчет')
  }

  return data
}

export function getPeriodComparison(params, signal) {
  return getJson(`/period-comparison/${buildQuery(params)}`, { signal })
}

export function getCorrelationMeters(signal) {
  return getJson('/correlation-meters/', { signal })
}

function postJson(path, payload, signal) {
  return getJson(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
  })
}

export function getCorrelationMatrix(selection, signal) {
  return postJson('/correlation-matrix/', selection, signal)
}

export function saveTestResult(payload, signal) {
  return postJson('/saved-results/', payload, signal)
}

export function getSavedTestResults(page, signal) {
  return getJson(`/saved-results/${buildQuery({ page })}`, { signal })
}

export function getSavedTestResult(id, signal) {
  return getJson(`/saved-results/${encodeURIComponent(id)}/`, { signal })
}
