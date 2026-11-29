const DAY_MS = 86400000
const DATE_FORMAT = new Intl.DateTimeFormat('ru', { timeZone: 'UTC', day: '2-digit', month: '2-digit', year: 'numeric' })
const PERCENT_FORMAT = new Intl.NumberFormat('ru', { maximumFractionDigits: 1 })
const CHECK_FORMAT = new Intl.DateTimeFormat('ru', { timeZone: 'Europe/Moscow', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })

export function moscowToday(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en', { timeZone: 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now)
  const value = (type) => parts.find(part => part.type === type).value
  return `${value('year').padStart(4, '0')}-${value('month')}-${value('day')}`
}

export function buildCalendar(year) {
  const start = new Date(`${String(year).padStart(4, '0')}-01-01T00:00:00Z`)
  const end = new Date(`${String(year + 1).padStart(4, '0')}-01-01T00:00:00Z`)
  const length = Math.round((end - start) / DAY_MS)
  const offset = (start.getUTCDay() + 6) % 7
  const count = Math.ceil((offset + length) / 7)
  const first = start.getTime() - offset * DAY_MS
  const weeks = Array.from({ length: count }, (_, column) => Array.from({ length: 7 }, (_, row) => {
    const timestamp = first + (column * 7 + row) * DAY_MS
    return timestamp >= start.getTime() && timestamp < end.getTime() ? new Date(timestamp).toISOString().slice(0, 10) : null
  }))
  const months = Array.from({ length: 12 }, (_, month) => {
    const date = new Date(`${String(year).padStart(4, '0')}-${String(month + 1).padStart(2, '0')}-01T00:00:00Z`)
    return { column: Math.floor(((date - start) / DAY_MS + offset) / 7), label: new Intl.DateTimeFormat('ru', { month: 'short', timeZone: 'UTC' }).format(date).replace('.', '') }
  })
  return { weeks, months, firstDate: weeks.flat().find(Boolean), lastDate: weeks.flat().filter(Boolean).at(-1) }
}

export function moveCalendarFocus(date, key, first, last) {
  const delta = { ArrowLeft: -7, ArrowRight: 7, ArrowUp: -1, ArrowDown: 1 }[key]
  if (delta === undefined) return date
  const moved = new Date(Date.parse(`${date}T00:00:00Z`) + delta * DAY_MS).toISOString().slice(0, 10)
  return moved < first ? first : moved > last ? last : moved
}

export function pendingDay(date, today) {
  return { date, state: date === today ? 'unfinished' : date > today ? 'future' : 'pending', completeness_percent: null, evaluated_meters: 0, unknown_meters: 0, limitations: {} }
}

const REASONS = { reference_unavailable: 'нет эталона', history_incomplete: 'неполная история', source_unavailable: 'источник недоступен', pending: 'проверка не завершена' }

export function completenessTooltip(point, total) {
  const date = DATE_FORMAT.format(new Date(`${point.date}T00:00:00Z`))
  const descriptions = { pending: 'Проверка…', unfinished: 'День не завершён', future: 'Будущая дата', unknown: 'Нет оценки' }
  const known = typeof point.completeness_percent === 'number' && Number.isFinite(point.completeness_percent)
  const value = known ? `${PERCENT_FORMAT.format(point.completeness_percent)}% · оценено ${point.evaluated_meters}/${total}` : descriptions[point.state] ?? 'Нет оценки'
  const limits = Object.entries(point.limitations ?? {}).filter(([, count]) => count > 0).map(([reason, count]) => reason === 'stale_data' ? 'сохранённая проверка, обновляется' : `${REASONS[reason] ?? 'не удалось оценить'} — ${count}`)
  const lines = [date, value]
  if (limits.length) lines.push(`Ограничения: ${limits.join('; ')}`)
  if (point.data_checked_from) lines.push(`Проверено: ${CHECK_FORMAT.format(new Date(point.data_checked_from))}`)
  return lines
}
