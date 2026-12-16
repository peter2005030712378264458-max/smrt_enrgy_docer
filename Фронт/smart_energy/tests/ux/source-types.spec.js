import { test, expect } from '@playwright/test'

for (const kind of ['postgresql', 'mongodb']) test('connect ' + kind, async ({ page }) => {
  const calls = []
  let saved
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const req = route.request()
    const key = new URL(req.url()).pathname.split('/').at(-2)
    if (req.method() === 'POST' && ['test', 'connections'].includes(key)) {
      const body = req.postDataJSON()
      calls.push([key, body.kind, body.port])
      return route.fulfill({ json: { alias: 'demo' } })
    }
    if (key === 'profiles' && req.method() === 'POST') {
      saved = { id:'mapped', document:{...req.postDataJSON(), columns:{}} }
      return route.fulfill({ json:saved })
    }
    const data = { refresh: { access: 'test' }, me: { id: 1, email: 'demo@example.invalid' },
      capabilities: { can_manage: true }, connections: ['demo', 'paradigm'], profiles: saved ? [saved] : [], jobs: [], schedule: {directory_published_at:'2026-10-12T10:00:00Z'},
      'source-info': { kind, objects: [{name:'readings'}] } }
    return route.fulfill({ json: data[key] ?? {} })
  })
  await page.goto('/aggregation')
  const connection = page.getByRole('combobox', { name:'Подключение', exact:true })
  await expect(connection).toHaveValue('paradigm')
  await connection.selectOption('__add_connection__')
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('СУБД').selectOption(kind)
  for (const [label, value] of Object.entries({'Имя подключения':'demo','Сервер':'db.example.org',
    'База данных':'energy','Пользователь':'reader','Пароль':'test-only'})) {
    await dialog.getByLabel(label).fill(value)
  }
  await dialog.getByText('Проверить подключение').click()
  await expect(dialog.getByRole('status')).toBeVisible()
  await dialog.getByText('Проверить и сохранить').click()
  await expect(dialog).toHaveCount(0)
  await expect(connection).toHaveValue('demo')
  expect(calls).toEqual(['test','connections'].map(key => [key, kind, kind === 'mongodb' ? 27017 : 5432]))
  expect(await page.content()).not.toContain('test-only')
  await page.getByRole('button', { name:'Показать таблицы и коллекции' }).click()
  await expect(page.locator('#source-tables option')).toHaveCount(1)
  await expect(page.getByText(/Справочник опубликован/)).toBeVisible()
  if (kind === 'postgresql') await page.getByText('Настроить собственную схему').click()
  const editor = page.locator('.aggregation-datasets')
  if (kind === 'mongodb') {
    await editor.getByLabel('Массив объектов').fill('readings')
    await expect(editor.getByText(/не гарантирует/)).toBeVisible()
  }
  await editor.getByLabel('(ts)').fill(kind === 'mongodb' ? 'item.time' : 'ts')
  await editor.getByRole('combobox', {name:'Набор', exact:true}).selectOption('links')
  await editor.getByText('Добавить набор').click()
  await editor.getByLabel('(room)').fill(kind === 'mongodb' ? 'item.room' : 'room')
  await page.getByText(/Подтверждаю соответствия/).click()
  await page.getByText('Сохранить новую версию').click()
  await expect(page.getByText(/Новая версия сохранена/)).toBeVisible()
  expect(saved.document.datasets.links.fields.room).toBeTruthy()
  await editor.getByLabel('(room)').fill('changed')
  await expect(page.getByText('Сохранить новую версию')).toBeDisabled()
  await page.getByRole('button', {name:'Пересчёт', exact:true}).click()
  await expect(page.getByText('Записать агрегаты')).toBeDisabled()
})
