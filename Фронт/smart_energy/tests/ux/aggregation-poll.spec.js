import { test, expect } from '@playwright/test'

for (const staff of [true, false]) test('aggregation polling staff=' + staff, async ({ page }) => {
  let details = 0
  let requests = 0
  let active = 0
  let peak = 0
  let polls = 0
  let changed = false
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const k = new URL(route.request().url()).pathname.split('/').at(-2)
    if (!['me', 'refresh', 'capabilities'].includes(k)) requests++
    if (k === 'schedule' && route.request().method() === 'POST') changed = true
    if (k === 'one') {
      details++
      return route.fulfill({ json: { id: 'one', kind: 'preview', events: [{ event: 'day' }] } })
    }
    if (k === 'jobs') {
      expect(new URL(route.request().url()).searchParams.get('compact')).toBe('1')
      const jobs = changed ? [{ id: 'one', created_at: '2026-10-10', kind: 'preview', status: 'succeeded', completed_days: 1, skipped_days: 0, warnings: [] }] : []
      peak = Math.max(peak, ++active)
      if (++polls === 2) await new Promise(resolve => setTimeout(resolve, 5000))
      active--
      return route.fulfill({ json: jobs })
    }
    const data = { refresh: { access: 'test' }, me: { id: 1, email: 'test@example.invalid' },
      capabilities: { can_manage: staff }, connections: [], profiles: [], schedule: {} }
    await route.fulfill({ json: data[k] ?? {} })
  })
  await page.goto('/aggregation')
  if (!staff) {
    await expect(page.getByText(/Управление доступно операторам/)).toBeVisible()
    expect(requests).toBe(0)
    return
  }
  await page.getByText('Расписание и история').click()
  await expect.poll(() => polls, { timeout: 8000 }).toBe(2)
  await page.getByText('Сохранить время повтора').click()
  await expect(page.getByRole('cell', { name: 'Готово' })).toBeVisible({ timeout: 8000 })
  expect(details).toBe(0)
  await page.locator('.aggregation-link').click()
  await expect(page.getByText('Подробный журнал')).toBeVisible()
  expect(details).toBe(1)
  expect(peak).toBe(1)
  expect(polls).toBe(3)
  await page.goto('about:blank')
  await page.waitForTimeout(3300)
  expect(polls).toBe(3)
})
