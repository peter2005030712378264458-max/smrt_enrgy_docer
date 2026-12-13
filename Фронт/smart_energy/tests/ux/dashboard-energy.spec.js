import { test, expect } from '@playwright/test'
import { completenessFixture } from './completenessFixture.js'

test('available consumption fills the ranking, leader and room chart without masking zero', async ({ page }) => {
  const timestamp = '2026-10-15T00:00:00+03:00'
  const queries = []
  const data = {
    refresh: { access: 'test' }, me: { email: 'user@example.invalid' }, capabilities: { can_manage: false },
    filters: { devices: [], date_range: { date_from: timestamp, date_to: timestamp } },
    timeseries: { points: [] }, summary: { total_energy_kwh: null, available_energy_kwh: 47 },
    'device-completeness': completenessFixture(),
    'device-availability': { state: 'ready', rows: [], summary: { total: 0 } },
    'top-devices': [
      { data_name: 'Meter A', energy_kwh: null, available_energy_kwh: 47 },
      { data_name: 'Meter B', energy_kwh: 0, available_energy_kwh: 7 },
      { data_name: 'Meter C', energy_kwh: null, available_energy_kwh: null },
    ],
    'room-loads': [
      { room: '101', energy_kwh: null, available_energy_kwh: 47 },
      { room: '102', energy_kwh: 0, available_energy_kwh: 7 },
      { room: '103', energy_kwh: null, available_energy_kwh: null },
    ],
  }
  await page.route(url => url.pathname.startsWith('/api/'), route => {
    const url = new URL(route.request().url())
    const key = url.pathname.split('/').at(-2)
    if (['top-devices', 'room-loads'].includes(key)) queries.push(url.searchParams.get('energy_mode'))
    return route.fulfill({ json: data[key] ?? {} })
  })
  await page.goto('/dashboard')
  const rows = page.locator('.energy-event-item')
  await expect(rows).toHaveCount(2)
  await expect(rows.first()).toContainText('47,00 кВт·ч')
  await expect(rows.first().locator('.energy-partial')).toBeVisible()
  await expect(rows.last()).toContainText('0,00 кВт·ч')
  await expect(rows.last().locator('.energy-partial')).toHaveCount(0)
  await expect(page.locator('.energy-summary-list')).toContainText('47,00 кВт·ч · по доступным данным')
  const chart = page.locator('.energy-room-chart')
  await expect(chart.getByText('101 *', { exact: true })).toBeVisible()
  await expect(chart.getByText('102', { exact: true })).toBeVisible()
  await expect(chart.getByText('103', { exact: true })).toHaveCount(0)
  await expect(page.getByText('* По доступным данным', { exact: true })).toBeVisible()
  await chart.locator('.recharts-bar-rectangle path').first().hover()
  await expect(chart.locator('.recharts-tooltip-wrapper')).toContainText('47 кВт·ч')
  expect(queries).toEqual(['auto', 'auto'])
})
