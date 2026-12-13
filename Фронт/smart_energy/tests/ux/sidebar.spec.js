import { test, expect } from '@playwright/test'
import { completenessFixture } from './completenessFixture.js'

test('dashboard order and shared sidebar survive section changes', async ({ page }, testInfo) => {
  const timestamp = '2026-10-15T00:00:00+03:00'
  const points = Array.from({ length: 24 }, (_, hour) => ({
    timestamp: timestamp.replace('T00', 'T' + String(hour).padStart(2, '0')),
    value: null, available_value: 35 + 15 * Math.sin(hour / 3), total_meters: 3, available_meters: 2,
  }))
  const data = {
    refresh: { access: 'test' }, me: { email: 'user@example.invalid', first_name: 'Анна' },
    capabilities: { can_manage: true, stored_energy_enabled: true },
    filters: { devices: [], date_range: { date_from: timestamp, date_to: timestamp } },
    timeseries: { points }, summary: { devices_count: 3, available_energy_kwh: 840 },
    'top-devices': [{ data_name: 'Корпус 1', energy_kwh: 500, max_power_kw: 30 }],
    'room-loads': [], 'device-completeness': completenessFixture(),
    'device-availability': { state: 'ready', from: timestamp, to_exclusive: '2026-10-16T00:00:00+03:00', checked_at: timestamp, rows: [], summary: { total: 3, ok: 3 } },
    profiles: [], jobs: [], schedule: {}, connections: [], reports: { results: [], count: 0, page_size: 20 },
  }
  await page.route(url => url.pathname.startsWith('/api/'), route => {
    const key = new URL(route.request().url()).pathname.split('/').at(-2)
    if (key === 'settings') return route.fulfill({ status: 503, json: { detail: 'Настройки недоступны' } })
    return route.fulfill({ json: data[key] ?? {} })
  })
  await page.goto('/dashboard')
  const nav = page.getByRole('navigation', { name: 'Навигация' })
  await expect(nav.getByRole('link')).toHaveCount(5)
  await expect(page.getByText('Учтено счётчиков: 2 из 3')).toBeVisible()
  const order = await page.locator('.energy-kpi-grid, .energy-chart-panel, .availability-panel')
    .evaluateAll(items => items.map(item => item.getBoundingClientRect().top))
  expect(order).toHaveLength(3)
  expect(order[0]).toBeLessThan(order[1])
  expect(order[1]).toBeLessThan(order[2])
  await page.waitForTimeout(1800) // Allow the chart entrance animation to finish for the screenshot.
  await page.screenshot({ path: testInfo.outputPath('overview.png') })

  const sidebar = await nav.elementHandle()
  for (const name of ['Источники и агрегации', 'Уведомления', 'Дашборд']) {
    const link = nav.getByRole('link', { name, exact: true })
    await link.click()
    await expect(link).toHaveAttribute('aria-current', 'page')
    await expect(link.locator('svg')).toBeVisible()
    await expect(page.locator('.energy-main h1')).toContainText(name)
    expect(await sidebar.evaluate(element => element.isConnected)).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  }
})
