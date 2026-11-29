import { test, expect } from '@playwright/test'
import { completenessFixture } from './completenessFixture.js'

test.use({ timezoneId: 'America/Los_Angeles', hasTouch: true })

async function setup(page, { pending = false, error = false } = {}) {
  await page.clock.setFixedTime(new Date('2026-11-05T09:00:00Z'))
  const calls = []
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const url = new URL(route.request().url())
    const path = url.pathname
    let data = {}
    if (path.includes('/auth/refresh')) data = { access: 'isolated-browser-token' }
    else if (path.includes('/auth/me')) data = { id: 1, email: 'test@example.invalid', is_staff: false }
    else if (path.endsWith('/capabilities')) data = { can_manage: false }
    else if (path.endsWith('/device-completeness/')) {
      calls.push(url.searchParams.get('year'))
      data = error ? { state: 'error' } : pending && calls.length <= 2 ? { state: 'pending', year: 2026, progress: { checked_days: 10, total_days: 339 } } : completenessFixture(Number(url.searchParams.get('year')))
    } else if (path.endsWith('/device-availability/')) data = { state: 'ready', rows: [], summary: { total: 0, no_data: 0, low_data: 0, unknown: 0, ok: 0 } }
    else if (path.endsWith('/filters/')) data = { date_range: { date_from: '2026-11-03T00:00:00+03:00', date_to: '2026-11-04T23:00:00+03:00' }, devices: [] }
    else if (path.endsWith('/summary/')) data = { devices_count: 49 }
    else if (path.endsWith('/timeseries/')) data = { points: [] }
    else if (path.endsWith('/top-devices/') || path.endsWith('/room-loads/')) data = []
    await route.fulfill({ json: data })
  })
  await page.goto('/dashboard')
  return calls
}

test('calendar, quiet tooltip, zero and limits in both themes', async ({ page }, testInfo) => {
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  const calls = await setup(page)
  const panel = page.getByRole('article', { name: 'Полнота данных датчиков' })
  await expect(panel.locator('button[data-date]')).toHaveCount(365)
  const partial = panel.locator('[data-date="2026-11-03"]')
  await partial.scrollIntoViewIfNeeded()
  await partial.hover()
  await expect(panel.getByRole('tooltip')).toContainText('78% · оценено 150/153')
  await expect(panel.getByRole('tooltip')).toContainText('нет эталона — 3')
  await expect(panel.locator('[data-date="2026-11-04"]')).toHaveAttribute('data-percent', '0')
  await expect(panel.locator('[data-date="2026-11-05"]')).toHaveAttribute('data-state', 'unfinished')
  await partial.focus()
  await page.keyboard.press('ArrowDown')
  await expect(panel.locator('[data-date="2026-11-04"]')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(panel.getByRole('tooltip')).toHaveCount(0)
  const count = calls.length
  await page.getByRole('combobox', { name: 'Период', exact: true }).selectOption('7d')
  await expect(panel.getByRole('spinbutton', { name: 'Год полноты данных' })).toHaveValue('2026')
  expect(calls.length).toBe(count)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await panel.screenshot({ path: `../../.venv/completeness-checks/calendar-${testInfo.project.name}.png` })
  await page.getByRole('button', { name: 'Включить тёмную тему' }).click()
  await panel.screenshot({ path: `../../.venv/completeness-checks/calendar-dark-${testInfo.project.name}.png` })
  expect(errors).toEqual([])
})

test('year change displays leap day and cannot be replaced by an old response', async ({ page }) => {
  await setup(page)
  const panel = page.getByRole('article', { name: 'Полнота данных датчиков' })
  let release
  const gate = new Promise(resolve => { release = resolve })
  await page.route(url => url.pathname.endsWith('/device-completeness/') && url.searchParams.get('year') === '2025', async route => {
    await gate
    try { await route.fulfill({ json: completenessFixture(2025) }) } catch { /* cancelled old request */ }
  })
  const requested = page.waitForRequest(url => url.url().includes('year=2025'))
  await panel.getByRole('button', { name: 'Предыдущий год полноты' }).click()
  await requested
  await panel.getByRole('button', { name: 'Предыдущий год полноты' }).click()
  await expect(panel.locator('button[data-date]')).toHaveCount(366)
  await expect(panel.locator('[data-date="2024-02-29"]')).toHaveCount(1)
  release()
  await expect(panel.getByRole('grid')).toHaveAttribute('aria-label', 'Полнота данных за 2024 год')
})

test('pending polls, failure can retry, and cells work by touch', async ({ page }) => {
  await setup(page, { pending: true })
  const panel = page.getByRole('article', { name: 'Полнота данных датчиков' })
  await expect(panel.getByRole('status')).toContainText('10/339')
  await expect(panel.locator('[data-date="2026-11-03"]')).toHaveAttribute('data-percent', '78', { timeout: 10000 })
  const cell = panel.locator('[data-date="2026-11-03"]')
  await cell.scrollIntoViewIfNeeded()
  await cell.tap()
  await expect(panel.getByRole('tooltip')).toContainText('03.11.2026')
  await expect(panel.getByRole('dialog')).toHaveCount(0)
  await page.route(url => url.pathname.endsWith('/device-completeness/'), route => route.fulfill({ json: { state: 'error' } }))
  await panel.getByRole('button', { name: 'Предыдущий год полноты' }).click()
  await expect(panel.getByRole('alert')).toContainText('Не удалось загрузить карту')
  await page.unroute(url => url.pathname.endsWith('/device-completeness/'))
  await page.route(url => url.pathname.endsWith('/device-completeness/'), route => route.fulfill({ json: completenessFixture(2025) }))
  await panel.getByRole('button', { name: 'Повторить', exact: true }).click()
  await expect(panel.locator('[data-date="2025-11-03"]')).toHaveAttribute('data-percent', '78')
})

test('manual history refresh keeps the cached calendar visible', async ({ page }) => {
  await setup(page)
  const panel = page.getByRole('article', { name: 'Полнота данных датчиков' })
  const cell = panel.locator('[data-date="2026-11-03"]')
  await expect(cell).toHaveAttribute('data-percent', '78')
  let ready = false
  await page.route(url => url.pathname.endsWith('/device-completeness/'), async route => {
    const data = completenessFixture()
    if (!ready) {
      data.state = 'pending'
      data.days = data.days.map(point => point.completeness_percent === null ? point : { ...point, is_stale: true, limitations: { ...point.limitations, stale_data: point.evaluated_meters } })
    } else data.days.find(point => point.date === '2026-11-03').completeness_percent = 79
    await route.fulfill({ json: data })
  })
  const requested = page.waitForRequest(request => request.url().includes('device-completeness/') && new URL(request.url()).searchParams.get('refresh') === '1')
  await panel.getByRole('button', { name: 'Перепроверить историю полноты' }).click()
  await requested
  await expect(cell).toHaveAttribute('data-percent', '78')
  await cell.scrollIntoViewIfNeeded()
  await cell.hover()
  await expect(panel.getByRole('tooltip')).toContainText('сохранённая проверка')
  ready = true
  await expect(cell).toHaveAttribute('data-percent', '79', { timeout: 10000 })
})
