import { test, expect } from '@playwright/test'

test('MongoDB from staff connection to scheduled job', async ({ page, baseURL }, info) => {
  test.skip(baseURL !== 'https://127.0.0.1:15443' || info.project.name !== 'desktop')
  test.setTimeout(60000)
  const login = await page.request.post('/api/auth/login/', {
    data: { email:'operator@example.test', password:'AdapterTest123!' },
  })
  expect(login.status()).toBe(200)
  const headers = { Authorization:'Bearer ' + (await login.json()).access }
  await page.goto('/aggregation')
  await page.getByRole('combobox', { name:'Подключение', exact:true }).selectOption('__add_connection__')
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('СУБД').selectOption('mongodb')
  const alias = 'fixture' + Date.now()
  for (const [label, value] of Object.entries({'Имя подключения':alias, 'Сервер':'mongo',
    'База данных':'customer', 'Пользователь':'reader', 'Пароль':'read-only'})) {
    await dialog.getByLabel(label).fill(value)
  }
  await dialog.getByText('Проверить и сохранить').click()
  await expect(dialog).toHaveCount(0)
  await page.getByText('Показать таблицы и коллекции',{exact:true}).click()
  const editor = page.locator('.aggregation-datasets')
  for (const [name, object, array, fields] of [
    ['electricity','packets','readings',{ts:'item.time',sensor_name:'root.device.code',
      p1:'item.values.a',p2:'item.values.b',p3:'item.values.c'}],
    ['devices','devices','',{id:'root.device.code',name:'root.device.code',type:'root.kind'}],
    ['rooms','rooms','',{id:'root.room',number:'root.room'}],
    ['links','packets','rooms',{device:'root.device.code',room:'item.room'}],
  ]) {
    await editor.getByRole('combobox',{name:'Набор',exact:true}).selectOption(name)
    if (['rooms','links'].includes(name)) await editor.getByText('Добавить набор').click()
    await editor.getByLabel('Коллекция набора').fill(object)
    if (array) await editor.getByLabel('Массив объектов').fill(array)
    for (const [key,path] of Object.entries(fields)) await editor.getByLabel('('+key+')').fill(path)
  }
  await page.getByText(/Подтверждаю соответствия/).click()
  await page.getByText('Сохранить новую версию').click()
  await expect(page.getByText(/Новая версия сохранена/)).toBeVisible()
  await page.getByText('Пересчёт',{exact:true}).click()
  await page.getByLabel('С даты включительно').fill('2026-10-15')
  await page.getByLabel('До даты, не включая').fill('2026-10-16')
  await page.getByText('Предварительный расчёт без записи').click()
  await expect(page.getByText(/Предварительный расчёт пройден/)).toBeVisible({timeout:15000})
  await page.getByText('Источник и соответствия').click()
  await page.getByText('Активировать проверенную версию').click()
  await expect(page.getByText(/Профиль активирован/)).toBeVisible()
  await page.getByText('Расписание и история').click()
  await page.getByText('Включить расписание',{exact:true}).click()
  await expect.poll(async () => {
    const response = await page.request.get('/api/aggregation/jobs/?compact=1',{headers})
    return (await response.json()).find(job => job.kind === 'scheduled')?.status
  }, {timeout:20000}).toBe('succeeded')
  await page.getByText('Выключить расписание',{exact:true}).click()
})
