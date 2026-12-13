import { test, expect } from '@playwright/test'

for (const staff of [true, false]) test('aggregation polling staff=' + staff, async ({ page }) => {
  let requests = 0
  let active = 0
  let peak = 0
  let polls = 0
  let changed = false
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const k = new URL(route.request().url()).pathname.split('/').at(-2)
    if (!['me', 'refresh', 'capabilities'].includes(k)) requests++
    if (k === 'schedule' && route.request().method() === 'POST') changed = true
    if (k === 'jobs') {
      const jobs = changed ? [{ id: 'one', created_at: '2026-10-10', kind: 'preview', status: 'succeeded', events: [] }] : []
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
  expect(peak).toBe(1)
  expect(polls).toBe(3)
  await page.goto('about:blank')
  await page.waitForTimeout(3300)
  expect(polls).toBe(3)
})
