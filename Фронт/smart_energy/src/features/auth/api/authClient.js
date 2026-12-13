import { API_BASE, refresh } from './authApi.js'
import { clearAccessToken, getAccessToken, setAccessToken } from '../model/authStore.js'
import { buildApiUrl } from '../../../shared/api/config.js'

let refreshPromise = null

export async function refreshAccessToken() {
  if (!refreshPromise) {
    refreshPromise = refresh()
      .then(async (response) => {
        if (!response.ok) {
          throw new Error('Не удалось обновить сессию')
        }

        const data = await response.json()
        setAccessToken(data.access)
        return data.access
      })
      .finally(() => {
        refreshPromise = null
      })
  }

  return refreshPromise
}

export async function authorizedRequest(path, options = {}, { retry = true, propagateRefreshError = false } = {}) {
  const send = token => {
    const headers = new Headers(options.headers)
    if (token) headers.set('Authorization', 'Bearer ' + token)
    return fetch(buildApiUrl(path), { ...options, headers, credentials: 'include' })
  }
  const token = getAccessToken()
  const response = await send(token)
  if (response.status !== 401 || !retry) return response

  options.signal?.throwIfAborted()
  try {
    // A concurrent request might have already refreshed this token.
    if (!getAccessToken() || token === getAccessToken()) await refreshAccessToken()
  } catch (error) {
    if (propagateRefreshError) throw error
    clearAccessToken()
    return response
  }
  options.signal?.throwIfAborted()
  return send(getAccessToken())
}

export function apiRequest(path, options = {}, retry = true) {
  return authorizedRequest(API_BASE + path, options, { retry: retry && path !== '/refresh/' })
}
