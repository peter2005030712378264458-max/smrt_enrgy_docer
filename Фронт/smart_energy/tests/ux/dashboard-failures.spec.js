import { test, expect } from '@playwright/test'
import { completenessFixture } from './completenessFixture.js'

test('summary and rooms fail independently and recover', async ({ page }) => {
  const timestamp = '2026-10-15T00:00:00+03:00'
  await page.route(url => url.pathname.startsWith('/api/'), route => {
    const url = new URL(route.request().url())
    const name = url.searchParams.get('data_name')
    const endpoint = url.pathname.split('/').at(-2)
    if (endpoint === 'summary' && name || endpoint === 'room-loads' && name === 'A') {
      return route.fulfill({ status: 503, json: {} })
    }
    const responses = {
      refresh: { access: 'test' }, me: { id: 1, email: 'test@example.invalid' }, capabilities: { can_manage: false },
      filters: { devices: ['A', 'B'].map(data_name => ({ data_name })), date_range: { date_from: timestamp, date_to: timestamp } },
      'device-completeness': completenessFixture(), 'device-availability': { state: 'ready', rows: [], summary: { total: 0 } },
      timeseries: { points: [{ timestamp, value: 0, total_meters: name === 'A' ? 1 : undefined }] },
      summary: { devices_count: 2 }, 'room-loads': [], 'top-devices': [],
    }
    return route.fulfill({ json: responses[endpoint] ?? {} })
  })
  await page.goto('/dashboard')
  const select = page.getByRole('combobox', { name: 'Счетчик', exact: true })
  const card = page.locator('.accent-danger .energy-kpi-card__value')
  const empty = page.getByText(/Нет подтверждённых значений энергии по помещениям/)
  const failed = page.getByText(/Не удалось загрузить потребление по помещениям/)
  await expect(empty).toBeVisible()
  await select.selectOption('A')
  await expect(failed).toBeVisible()
  await expect(empty).toHaveCount(0)
  await expect(card).toHaveText('1 шт.')
  await select.selectOption('B')
  await expect(empty).toBeVisible()
  await expect(failed).toHaveCount(0)
  await expect(card).toHaveText('— шт.')
  await select.selectOption('all')
  await expect(card).toHaveText('2 шт.')
  await expect(page.getByText(/Сводка недоступна/)).toHaveCount(0)
})

test('connections and analytics skip overview calls and ignore stale details', async ({ page }) => {
  const overview = []
  const details = []
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const url = new URL(route.request().url())
    const k = url.pathname.split('/').at(-2)
    if (['summary', 'top-devices', 'room-loads', 'timeseries'].includes(k)) overview.push(k)
    if (['A', 'B'].includes(k)) {
      details.push(url.searchParams.get('include_summary'))
      if (k === 'A') await new Promise(resolve => setTimeout(resolve, 300))
      return route.fulfill({ json: { consumers: [{ room: 'room-' + k }], breakers: [{ breaker: 'switch-' + k }] } })
    }
    const data = { refresh: { access: 'test' }, me: { email: 'user@example.invalid' },
      filters: { devices: ['A', 'B'].map(data_name => ({ data_name })),
        date_range: { date_from: '2026-10-10', date_to: '2026-10-11' } } }
    return route.fulfill({ json: data[k] ?? {} })
  })
  await page.goto('/analytics')
  await page.getByRole('link', { name: 'Связи' }).click()
  const select = page.getByRole('combobox').first()
  await select.selectOption('A')
  await expect.poll(() => details.length).toBe(1)
  await select.selectOption('B')
  await expect(page.getByText('room-B')).toBeVisible()
  await page.waitForTimeout(350)
  await expect(page.getByText('switch-B')).toBeVisible()
  expect(details).toEqual(['0', '0'])
  expect(overview).toEqual([])
})
