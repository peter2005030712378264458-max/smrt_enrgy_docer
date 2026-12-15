import { authorizedRequest } from '../../auth/api/authClient.js'

export async function aggregationRequest(path, payload, retry = true) {
  const headers = {}
  if (payload !== undefined) headers['Content-Type'] = 'application/json'
  const [operation, query] = path.split('?', 2)
  const response = await authorizedRequest(`/aggregation/${operation}/${query ? `?${query}` : ''}`, {
    method: payload === undefined ? 'GET' : 'POST',
    headers,
    body: payload === undefined ? undefined : JSON.stringify(payload),
  }, { retry, propagateRefreshError: true })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.detail ?? 'Не удалось выполнить операцию адаптера')
  return data
}

export function getSourceInfo(connection) {
  return aggregationRequest(`source-info?connection=${encodeURIComponent(connection)}`)
}

export async function getSourceTables(connection, retry = true) {
  const response = await authorizedRequest(`/aggregation/tables/?connection=${encodeURIComponent(connection)}`, {}, {
    retry, propagateRefreshError: true,
  })
  const data = await response.json()
  if (!response.ok) throw new Error(data.detail ?? 'Не удалось загрузить таблицы')
  return data
}
