import { refreshAccessToken } from '../../auth/api/authClient.js'
import { clearAccessToken, getAccessToken } from '../../auth/model/authStore.js'
import { buildApiUrl } from '../../../shared/api/config.js'

const DASHBOARD_API_BASE = '/consumption/dashboard'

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

async function dashboardRequest(path, options = {}, retry = true) {
  const headers = new Headers(options.headers ?? {})
  const accessToken = getAccessToken()

  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`)
  }

  const response = await fetch(buildApiUrl(`${DASHBOARD_API_BASE}${path}`), {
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

  return dashboardRequest(path, options, false)
}

async function getJson(path, options) {
  const response = await dashboardRequest(path, options)
  const data = await response.json().catch(() => ({}))

  if (!response.ok) {
    throw new Error(data.detail ?? data.error ?? 'Не удалось загрузить данные дашборда')
  }

  return data
}

export function getDashboardFilters() {
  return getJson('/filters/')
}

export function getDeviceAvailability(period, { signal, refresh = false } = {}) {
  return getJson(`/device-availability/${buildQuery({ period, refresh: refresh ? '1' : '0' })}`, { signal })
}

export function getDeviceCompleteness(year, { signal, refresh = false } = {}) {
  return getJson(`/device-completeness/${buildQuery({ year, refresh: refresh ? '1' : '0' })}`, { signal })
}

export function getDashboardSummary(params, signal) {
  return getJson(`/summary/${buildQuery(params)}`, { signal })
}

export function getDashboardTimeseries(params, signal) {
  return getJson(`/timeseries/${buildQuery(params)}`, { signal })
}

export function getTopDevices(params, signal) {
  return getJson(`/top-devices/${buildQuery(params)}`, { signal })
}

export function getRoomLoads(params, signal) {
  return getJson(`/room-loads/${buildQuery(params)}`, { signal })
}

export function getWeekdayHeatmap(params) {
  return getJson(`/weekday-heatmap/${buildQuery(params)}`)
}

export function getDeviceDetail(dataName, params, signal) {
  return getJson(`/devices/${encodeURIComponent(dataName)}/${buildQuery(params)}`, { signal })
}
