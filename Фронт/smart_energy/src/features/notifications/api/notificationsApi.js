import { refreshAccessToken } from '../../auth/api/authClient.js'
import { getAccessToken } from '../../auth/model/authStore.js'
import { buildApiUrl } from '../../../shared/api/config.js'

// Общая отправка запросов вкладки: настройки, отчёты, список счётчиков и расчёт.
export async function notificationsRequest(path, payload, retry = true, method = 'PATCH', signal) {
  // Прикладываем токен вошедшего пользователя.
  const headers = { Authorization: `Bearer ${getAccessToken() ?? ''}` }
  if (payload !== undefined) headers['Content-Type'] = 'application/json'
  // Без данных делаем GET; с данными — PATCH или явно переданный метод.
  const response = await fetch(buildApiUrl(`/notifications/${path}`), {
    method: payload === undefined ? 'GET' : method, headers, credentials: 'include',
    body: payload === undefined ? undefined : JSON.stringify(payload), signal,
  })
  // Если токен истёк, один раз обновляем его и повторяем тот же запрос.
  if (response.status === 401 && retry) {
    await refreshAccessToken()
    return notificationsRequest(path, payload, false, method, signal)
  }
  const data = await response.json().catch(() => ({}))
  // Ошибку сервера передаём странице, чтобы показать её рядом с формой.
  if (!response.ok) {
    const error = data.detail ?? Object.values(data)[0] ?? 'Не удалось загрузить уведомления'
    throw new Error(Array.isArray(error) ? error.join(' ') : String(error))
  }
  return data
}

// POST preview считает для показа; правило этим запросом не сохраняется.
export function previewNotifications(payload, { signal } = {}) {
  return notificationsRequest("preview/", payload, true, "POST", signal)
}
