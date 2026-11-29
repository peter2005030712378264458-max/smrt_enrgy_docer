import test from 'node:test'
import assert from 'node:assert/strict'
import { buildCalendar, completenessTooltip, moscowToday, moveCalendarFocus, pendingDay } from './completenessUtils.js'

test('calendar contains each date once including leap day and incomplete weeks', () => {
  for (const [year, count] of [[2024, 366], [2026, 365]]) {
    const { weeks, firstDate, lastDate, months } = buildCalendar(year)
    const dates = weeks.flat().filter(Boolean)
    assert.equal(dates.length, count)
    assert.equal(new Set(dates).size, count)
    assert.equal(firstDate, `${year}-01-01`)
    assert.equal(lastDate, `${year}-12-31`)
    assert.equal(months.length, 12)
    for (const week of weeks) for (const [row, date] of week.entries()) if (date) assert.equal((new Date(`${date}T12:00:00Z`).getUTCDay() + 6) % 7, row)
  }
  assert.ok(buildCalendar(2024).weeks.flat().includes('2024-02-29'))
  assert.equal(buildCalendar(2026).weeks[0][0], null)
})

test('Moscow date and uncompleted days are independent of browser timezone', () => {
  assert.equal(moscowToday(new Date('2026-11-04T22:00:00Z')), '2026-11-05')
  assert.equal(pendingDay('2026-11-05', '2026-11-05').state, 'unfinished')
  assert.equal(pendingDay('2026-11-06', '2026-11-05').state, 'future')
  assert.equal(pendingDay('2026-11-04', '2026-11-05').state, 'pending')
})

test('grid keyboard follows day rows and week columns and stays inside year', () => {
  const move = (date, key) => moveCalendarFocus(date, key, '2026-01-01', '2026-12-31')
  assert.equal(move('2026-11-03', 'ArrowRight'), '2026-11-10')
  assert.equal(move('2026-11-03', 'ArrowDown'), '2026-11-04')
  assert.equal(move('2026-01-01', 'ArrowLeft'), '2026-01-01')
  assert.equal(move('2026-12-31', 'ArrowDown'), '2026-12-31')
})

test('tooltip preserves zero, unknowns, evaluated denominator and limitations', () => {
  const point = { date: '2026-11-03', state: 'partial', completeness_percent: 0, evaluated_meters: 150, limitations: { reference_unavailable: 3 } }
  const text = completenessTooltip(point, 153).join(' ')
  assert.match(text, /0% · оценено 150\/153/)
  assert.match(text, /Ограничения: нет эталона — 3/)
  assert.match(completenessTooltip({ ...point, state: 'unknown', completeness_percent: null }, 153).join(' '), /Нет оценки/)
})

test('cached assessment is labelled as updating without changing its value', () => {
  const point = { date: '2026-11-03', state: 'partial', completeness_percent: 78, evaluated_meters: 150, limitations: { stale_data: 150 }, data_checked_from: '2026-11-05T00:00:00+03:00' }
  const text = completenessTooltip(point, 153).join(' ')
  assert.match(text, /78%/)
  assert.match(text, /сохранённая проверка, обновляется/)
  assert.match(text, /Проверено:/)
})
