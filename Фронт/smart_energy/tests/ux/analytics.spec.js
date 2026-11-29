import { expect, test } from '@playwright/test'

const catalog = Array.from({ length: 21 }, (_, i) => ({ id: String(i + 1), label: `Счётчик ${i + 1}` }))
const filters = {
  date_range: { date_from: '2026-10-01T00:00:00+03:00', date_to: '2026-10-31T23:00:00+03:00' },
  devices: [{ data_name: 'Meter 1', device_name: 'Счётчик 1' }],
}

async function openAnalytics(page, handle) {
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const request = route.request()
    const url = new URL(request.url())
    const response = await handle(url, request)
    if (response) {
      await route.fulfill(response).catch(error => {
        if (!String(error).includes('closed')) throw error
      })
      return
    }
    let data = {}
    if (url.pathname.endsWith('/auth/refresh/')) data = { access: 'isolated-test-token' }
    else if (url.pathname.endsWith('/auth/me/')) data = { id: 1, email: 'owner@example.invalid', is_staff: false }
    else if (url.pathname.endsWith('/filters/')) data = filters
    else if (url.pathname.endsWith('/top-devices/') || url.pathname.endsWith('/room-loads/')) data = []
    await route.fulfill({ json: data })
  })
  await page.goto('/analytics')
}

function matrixResponse({ meter_ids: meterIds, month, method, metric }) {
  return {
    month, method, start_at: `${month}-01T00:00:00+03:00`, unit: 'kWh', requested_metric: metric,
    metric: metric === 'auto' ? 'available_energy_kwh' : metric,
    meters: meterIds.map(id => catalog.find(meter => meter.id === id)),
    cells: meterIds.map((_, i) => meterIds.map((_, j) => {
      if (i === j) return { coefficient: 1, observations: 5 }
      if (i === 2 || j === 2) return { coefficient: null, observations: 2, reason: 'insufficient_overlap' }
      return { coefficient: method === 'pearson' ? -0.8 : 0, observations: 4 }
    })),
  }
}

test('matrix shows matching axes, zero and reasons, and ignores a superseded calculation', async ({ page }) => {
  const requests = []
  let releaseFirst
  const waitForRelease = new Promise(resolve => { releaseFirst = resolve })
  await openAnalytics(page, async (url, request) => {
    if (url.pathname.endsWith('/correlation-meters/')) return { json: { meters: catalog.slice(0, 3) } }
    if (url.pathname.endsWith('/correlation-matrix/')) {
      const selection = request.postDataJSON()
      requests.push(selection)
      if (requests.length === 1) await waitForRelease
      if (requests.length === 3) return { status: 503, json: { detail: 'Аналитический сервис не ответил вовремя' } }
      return { json: matrixResponse(selection) }
    }
    return null
  })

  await page.getByRole('button', { name: 'Корреляции', exact: true }).click()
  await page.getByLabel('Календарный месяц').fill('2026-10')
  const run = page.getByRole('button', { name: 'Построить матрицу' })
  await expect(run).toBeDisabled()
  for (const meter of catalog.slice(0, 3)) await page.getByRole('checkbox', { name: meter.label, exact: true }).check()
  await run.click()
  await expect(page.getByText('Рассчитываем корреляции по часовым агрегатам')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Сравнение периодов' })).toBeEnabled()
  await expect.poll(() => requests.length).toBe(1)
  await page.getByRole('combobox', { name: 'Метод', exact: true }).selectOption('spearman')
  await run.click()
  const table = page.getByRole('table', { name: 'Коэффициенты и число общих часов' })
  await expect(table.getByRole('rowheader')).toHaveText(catalog.slice(0, 3).map(meter => meter.label))
  await expect(table.getByRole('columnheader')).toHaveText(['Счётчик', ...catalog.slice(0, 3).map(meter => meter.label)])
  await expect(table.getByRole('row').nth(1).getByRole('cell').nth(1)).toHaveText(/0\s*4 ч/)
  await expect(table.getByText('Мало общих часов')).toHaveCount(4)
  releaseFirst()
  await expect(page.getByText('Спирмен · Доступная энергия за час, кВт·ч', { exact: false })).toBeVisible()
  await expect(page.getByText('Учтена энергия за измеренные участки часа.', { exact: false })).toBeVisible()
  expect(requests.map(item => item.method)).toEqual(['pearson', 'spearman'])
  expect(requests[1]).toEqual({ month: '2026-10', method: 'spearman', metric: 'auto', meter_ids: ['1', '2', '3'] })

  await page.getByRole('combobox', { name: 'Показатель', exact: true }).selectOption('energy_kwh')
  await run.click()
  await expect(page.getByRole('alert')).toContainText('Аналитический сервис не ответил вовремя')
  expect(requests[2].metric).toBe('energy_kwh')
  await expect(run).toBeEnabled()
})

test('twenty-meter matrix scrolls inside the panel and remains readable in both themes', async ({ page }) => {
  await openAnalytics(page, (url, request) => {
    if (url.pathname.endsWith('/correlation-meters/')) return { json: { meters: catalog } }
    if (url.pathname.endsWith('/correlation-matrix/')) return { json: matrixResponse(request.postDataJSON()) }
    return null
  })
  await page.getByRole('button', { name: 'Корреляции', exact: true }).click()
  await page.getByLabel('Календарный месяц').fill('2026-10')
  for (const meter of catalog.slice(0, 20)) await page.getByRole('checkbox', { name: meter.label, exact: true }).check()
  await expect(page.getByRole('checkbox', { name: 'Счётчик 21', exact: true })).toBeDisabled()
  await page.getByRole('button', { name: 'Построить матрицу' }).click()
  const region = page.getByRole('region', { name: 'Матрица корреляций по электросчётчикам' })
  await expect(region.getByRole('cell')).toHaveCount(400)
  expect(await region.evaluate(node => node.scrollWidth > node.clientWidth)).toBeTruthy()
  const scale = page.getByRole('img', { name: 'Шкала корреляции от −1 до +1' })
  await expect(scale).toBeVisible()
  await expect(scale.locator('.analytics-matrix-scale__gradient')).toHaveCSS('background-image', /linear-gradient/)
  const positive = region.locator('.analytics-matrix-cell--positive').first()
  const negative = region.locator('.analytics-matrix-cell--negative').first()
  expect(await positive.evaluate(node => getComputedStyle(node).backgroundColor))
    .not.toBe(await negative.evaluate(node => getComputedStyle(node).backgroundColor))
  await page.getByRole('button', { name: 'Включить тёмную тему' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await expect(region.getByRole('cell').first()).toContainText('1,000')
  await page.getByRole('button', { name: 'Включить светлую тему' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
})

test('saving keeps the executed test and loading settings starts no comparison', async ({ page }) => {
  const calls = []
  let entry
  let ran
  let removeMeter = false
  const calculatedAt = '2026-11-01T08:30:00+03:00'
  await openAnalytics(page, (url, request) => {
    const path = url.pathname
    if (path.endsWith('/filters/') && removeMeter) return { json: { ...filters, devices: [] } }
    if (path.endsWith('/period-comparison/')) {
      const params = Object.fromEntries(url.searchParams)
      calls.push(params)
      const parameters = {
        period_1: { date_from: params.period1_from, date_to: params.period1_to },
        period_2: { date_from: params.period2_from, date_to: params.period2_to },
        alpha: Number(params.alpha), alternative: params.alternative, filters: { data_name: params.data_name },
      }
      const result = { z_statistic: -2.5, z_critical: 1.65, reject_null: true, alpha: parameters.alpha, alternative: parameters.alternative }
      ran = { parameters, result, calculated_at: calculatedAt }
      return { json: { ...result, save_candidate: { snapshot: `issued-run-${calls.length}`, parameters, calculated_at: calculatedAt } } }
    }
    if (path.endsWith('/saved-results/') && request.method() === 'POST') {
      const body = request.postDataJSON()
      expect(body).toEqual({ name: 'Октябрьский тест', snapshot: 'issued-run-1' })
      entry = { id: 41, name: body.name, ...ran, saved_at: calculatedAt }
      return { json: entry, status: 201 }
    }
    if (path.endsWith('/saved-results/')) return { json: { count: entry ? 1 : 0, results: entry ? [entry] : [] } }
    if (path.endsWith('/saved-results/41/')) return { json: entry }
    return null
  })

  const level = page.getByRole('combobox', { name: 'Уровень значимости', exact: true })
  const comparison = page.getByRole('button', { name: 'Сравнить', exact: true })
  const start = page.getByRole('group', { name: 'Первый период' }).getByLabel('Начало')
  await page.getByRole('combobox', { name: 'Счетчик', exact: true }).selectOption('Meter 1')
  await level.selectOption('0.10')
  await comparison.click()
  await expect(page.getByText('Отвергаем H0', { exact: true })).toBeVisible()
  const originalStart = calls[0].period1_from
  expect(calls[0].include_snapshot).toBe('1')
  await level.selectOption('0.01')
  await start.fill('2026-10-02')
  await page.getByLabel('Имя результата').fill('Октябрьский тест')
  await page.getByRole('button', { name: 'Сохранить результат' }).click()
  await expect(page.getByText('Сохранено «Октябрьский тест»')).toBeVisible()

  await page.reload()
  const saved = page.getByRole('button', { name: 'Сохранённые результаты' })
  await saved.click()
  await page.getByRole('button', { name: 'Открыть результат' }).click()
  await expect(page.getByRole('heading', { name: 'Октябрьский тест' })).toBeVisible()
  await expect(page.getByText('-2,500', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Загрузить настройки' }).click()
  await expect(level).toHaveValue('0.10')
  await expect(start).toHaveValue(originalStart)
  await expect(page.getByRole('combobox', { name: 'Счетчик', exact: true })).toHaveValue('Meter 1')
  expect(calls).toHaveLength(1)
  await comparison.click()
  await expect.poll(() => calls.length).toBe(2)
  expect(calls[1]).toEqual(calls[0])

  removeMeter = true
  await page.reload()
  await saved.click()
  await page.getByRole('button', { name: 'Загрузить настройки' }).click()
  await expect(page.getByRole('alert')).toContainText('Сохранённые фильтры недоступны')
  expect(calls).toHaveLength(2)
})
