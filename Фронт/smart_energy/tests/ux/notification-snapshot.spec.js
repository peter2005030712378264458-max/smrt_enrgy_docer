import { test, expect } from '@playwright/test'

// Run with a successful, read-only preview supplied in memory. Do not write
// user data or login details into fixtures, screenshots or the test report.
test('complete hourly snapshot draws both curves without polling', async ({ page }) => {
  test.skip(!process.env.NOTIFICATION_PREVIEW_JSON)
  const result = JSON.parse(process.env.NOTIFICATION_PREVIEW_JSON)
  const baseline = result.rule
  let previews = 0
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    let json = {}
    if (path.endsWith('/refresh/')) json = { access: 'fixture' }
    if (path.endsWith('/me/')) json = { id: 1, email: 'preview@example.invalid' }
    if (path.endsWith('/settings/')) json = { baseline, enabled: false, threshold_percent: result.threshold_percent }
    if (path.endsWith('/reports/')) json = { results: [], count: 0, page_size: 20 }
    if (path.endsWith('/meters/')) json = { meters: baseline.meters.map(sensor_name => ({ sensor_name })) }
    if (path.endsWith('/preview/')) {
      if (req.method() === 'GET') json = { last_day: result.day }
      else {
        previews++
        const body = req.postDataJSON()
        expect(body.day).toBe(result.day)
        expect(body.baseline.meters).toEqual(baseline.meters)
        json = result
      }
    }
    await route.fulfill({ json })
  })
  await page.goto('/notifications')
  await expect(page.locator('.notification-curve .recharts-line-curve')).toHaveCount(2)
  await expect(page.locator('.notification-curve circle[r="5"]')).toHaveCount(result.anomaly_hours.length)
  await expect(page.locator('.notification-curve circle[r="2"], .notification-curve circle[r="5"]')).toHaveCount(24)
  expect(previews).toBe(1)
})
