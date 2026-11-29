export function completenessFixture(year = 2026) {
  const days = []
  for (let date = new Date(Date.UTC(year, 0, 1)); date.getUTCFullYear() === year; date.setUTCDate(date.getUTCDate() + 1)) {
    const value = date.toISOString().slice(0, 10)
    const future = value >= '2026-11-05'
    days.push({ date: value, state: future ? value === '2026-11-05' ? 'unfinished' : 'future' : 'known', completeness_percent: future ? null : 45, evaluated_meters: future ? 0 : 153, unknown_meters: 0, limitations: {}, data_checked_from: '2026-11-05T00:30:00+03:00' })
  }
  for (const point of days) {
    if (point.date.endsWith('-11-03')) Object.assign(point, { state: 'partial', completeness_percent: 78, evaluated_meters: 150, unknown_meters: 3, limitations: { reference_unavailable: 3 } })
    if (point.date.endsWith('-11-04')) point.completeness_percent = 0
  }
  return { state: 'partial', year, timezone: 'Europe/Moscow', as_of_date: '2026-11-05', total_meters: 153, days }
}
