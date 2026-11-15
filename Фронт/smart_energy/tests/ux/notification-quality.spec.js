import { test, expect } from '@playwright/test'

for (const insufficient of [false, true]) {
test(`available data: ${insufficient ? 'insufficient group' : 'valid zero'}, polling and layout`, async ({ page }, testInfo) => {
  let reads = 0, saves = 0
  await page.addInitScript(theme => localStorage.setItem('smart-energy-theme', theme), testInfo.project.name === 'mobile' ? 'dark' : 'light')
  const baseline = { method:'mean',window_mode:'last_n',history_days:3,minimum_days:1,day_group:'all',mode:'daily',absolute_threshold:'0',
    data_mode:'available',meters:['A','B'],min_time_percent:'90',min_meters_percent:insufficient ? '90' : '50' }
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const r=route.request(),path=new URL(r.url()).pathname
    let data={}
    if(path.includes('/auth/refresh')) data={access:'isolated-ui-fixture'}
    else if(path.includes('/auth/me')) data={id:1,email:'quality@example.invalid',is_staff:false}
    else if(path.includes('/notifications/meters')) data={meters:[{sensor_name:'A',model:'Electric'},{sensor_name:'B',model:'Electric'}]}
    else if(path.includes('/notifications/settings')) {
      if(r.method()==='PATCH') saves++
      data={enabled:false,threshold_percent:'20',mail_configured:false,email:'quality@example.invalid',baseline,...(r.method()==='PATCH'?r.postDataJSON():{})}
    } else if(path.includes('/notifications/reports')) data={results:[],count:0,page_size:20}
    else if(path.includes('/notifications/preview')) {
      if(r.method()==='GET') data={last_day:'2026-11-11'}
      else if(++reads===1) {
        await route.fulfill({status:202,json:{state:'pending',detail:'Чтение покрытия и энергии…'}});return
      } else data={day:'2026-11-11',status:insufficient ? 'insufficient' : 'normal',energy_kwh:insufficient ? null : 0,average_kwh:insufficient ? null : 0,checked_hours:insufficient ? 0 : 24,closed_hours:24,
        baseline_dates:['2026-11-10'],reference_days:[],explanation:'Проверено 24 часа',as_of:'2026-11-12T00:00:00Z',
        data_mode:'available',warning:'Покрытие времени отличается; пропуски могут влиять на отклонение.',
        curve:Array.from({length:24},(_,hour)=>({hour,time:`${hour}:00`,actual_kwh:insufficient ? null : 0,display_kwh:insufficient ? 10 : 0,expected_kwh:insufficient ? null : 0,
          lower:insufficient ? null : 0,upper:insufficient ? null : 0,sample_count:insufficient ? 0 : 1,reason:insufficient ? 'Недостаточная доля пригодных счётчиков группы' : '',anomaly:false,selected_meters:2,participating_meters:['A'],excluded_meters:['B'],
          meters_percent:50,coverage_percent:{A:95},reference_samples:[{day:'2026-11-10',coverage_percent:{A:100}}]}))}
    }
    await route.fulfill({json:data})
  })
  const errors=[];page.on('pageerror',e=>errors.push(e.message))
  await page.goto('/notifications')
  await expect(page.getByText(/Первое чтение истории/)).toBeVisible()
  await expect(page.getByRole('img',{name:/Фактическое и ожидаемое/})).toBeVisible({timeout:15000})
  await expect(page.getByText(/Покрытие времени отличается/)).toBeVisible()
  if (insufficient) {
    await expect(page.getByText(/Показаны доступные измерения без оценки отклонения/)).toBeVisible()
    await expect(page.getByText('Доступная энергия без сравнения', {exact:true})).toBeVisible()
    await expect(page.locator('.recharts-line-curve[stroke="#6f78d9"]')).toHaveCount(1)
    await expect(page.locator('.recharts-line-dots circle[fill="#2688bb"]')).toHaveCount(0)
    await expect(page.getByText(/Доступная энергия по группе:.*240,000 кВт·ч/)).toBeVisible()
  }
  await page.getByText('Почасовые данные и отклонения',{exact:true}).click()
  await page.getByText('Счётчики и полнота',{exact:true}).first().click()
  await expect(page.getByText('Исключены: B').first()).toBeVisible()
  await expect(page.getByText('A: 95,00%').first()).toBeVisible()
  expect(saves).toBe(0)
  await page.screenshot({path:testInfo.outputPath('quality.png'),fullPage:true})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBeTruthy()
  await page.getByLabel('Минимальная доля счётчиков, %').fill(insufficient ? '80' : '90')
  await expect(page.getByText(/Настройки изменены/)).toBeVisible()
  await page.getByRole('button',{name:'Сохранить правило'}).click()
  await expect(page.getByText(/Правило сохранено/)).toBeVisible()
  expect(saves).toBe(1)
  expect(errors).toEqual([])
})

}
