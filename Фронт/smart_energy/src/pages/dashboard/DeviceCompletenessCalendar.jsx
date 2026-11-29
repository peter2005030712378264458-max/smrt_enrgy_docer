import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { getDeviceCompleteness } from '../../features/dashboard/api/dashboardApi.js'
import { buildCalendar, completenessTooltip, moscowToday, moveCalendarFocus, pendingDay } from './completenessUtils.js'
import './deviceCompleteness.css'

const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']

function CalendarYear({ year }) {
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [request, setRequest] = useState({ attempt: 0, history: false })
  const [tooltip, setTooltip] = useState(null)
  const [focused, setFocused] = useState(null)
  const cells = useRef(new Map())
  const tooltipId = useId()
  const calendar = useMemo(() => buildCalendar(year), [year])
  const points = useMemo(() => new Map((result?.days ?? []).map(point => [point.date, point])), [result])
  const today = result?.as_of_date ?? moscowToday()
  const initialFocus = today.slice(0, 4) === String(year) ? new Date(Date.parse(`${today}T00:00:00Z`) - 86400000).toISOString().slice(0, 10) : calendar.lastDate
  const activeDate = focused ?? (initialFocus < calendar.firstDate ? calendar.firstDate : initialFocus)

  useEffect(() => {
    const abort = new AbortController()
    let active = true
    let timer
    async function load(refresh = false) {
      try {
        const data = await getDeviceCompleteness(year, { signal: abort.signal, refresh })
        if (!active) return
        if (!['pending', 'busy', 'ready', 'partial'].includes(data.state)) throw new Error(data.detail ?? 'Не удалось загрузить карту')
        setResult(data)
        if (data.state === 'pending' || data.state === 'busy') timer = setTimeout(() => load(), Math.max(3, data.poll_after_seconds ?? 3) * 1000)
      } catch (e) {
        if (active) setError(e.message)
      }
    }
    load(request.history)
    return () => { active = false; abort.abort(); clearTimeout(timer) }
  }, [year, request])

  function showTooltip(event, point) {
    const rect = event.currentTarget.getBoundingClientRect()
    setTooltip({ date: point.date, left: Math.max(8, Math.min(rect.left, window.innerWidth - 272)), top: rect.bottom + 8, above: rect.bottom > window.innerHeight - 180 })
  }

  function handleKey(event, date) {
    if (event.key === 'Escape') { setTooltip(null); return }
    const next = moveCalendarFocus(date, event.key, calendar.firstDate, calendar.lastDate)
    if (next !== date || event.key.startsWith('Arrow')) {
      event.preventDefault()
      setFocused(next)
      cells.current.get(next)?.focus()
    }
  }

  function retry() { setError(''); setRequest(value => ({ attempt: value.attempt + 1, history: false })) }

  function refreshHistory() {
    setError('')
    setResult(previous => previous ? { ...previous, state: 'pending', progress: {}, days: previous.days?.map(point => point.completeness_percent === null ? point : { ...point, state: 'partial', is_stale: true, limitations: { ...point.limitations, stale_data: point.evaluated_meters } }) } : null)
    setRequest(value => ({ attempt: value.attempt + 1, history: true }))
  }

  const pending = !result || result.state === 'pending' || result.state === 'busy'
  const point = tooltip ? points.get(tooltip.date) ?? pendingDay(tooltip.date, today) : null

  if (error) return <div className="completeness-error" role="alert">{error}<button className="energy-ghost-button" type="button" onClick={retry}>Повторить</button></div>
  if (!pending && result.total_meters === 0) return <div className="completeness-status" role="status">Нет электросчётчиков</div>

  return <>
    {pending && <div className="completeness-status" role="status">{result?.state === 'busy' ? 'Ожидание проверки…' : 'Проверка…'}{result?.progress?.total_days > 0 ? ` ${result.progress.checked_days}/${result.progress.total_days}` : ''}</div>}
    <div className="completeness-scroll" onScroll={() => setTooltip(null)}>
      <div className="completeness-body" style={{ '--calendar-weeks': calendar.weeks.length }}>
        <div className="completeness-months" aria-hidden="true">{calendar.months.map(month => <span key={month.label} style={{ gridColumn: `${month.column + 2} / span ${Math.min(3, calendar.weeks.length - month.column)}` }}>{month.label}</span>)}</div>
        <div role="grid" aria-label={`Полнота данных за ${year} год`} aria-rowcount={7} aria-colcount={calendar.weeks.length + 1}>
          {WEEKDAYS.map((weekday, row) => <div role="row" className="completeness-row" key={weekday}>
            <span role="rowheader" className="completeness-weekday">{weekday}</span>
            {calendar.weeks.map((week, column) => {
              const date = week[row]
              if (!date) return <span role="gridcell" className="completeness-padding" key={column} />
              const item = points.get(date) ?? pendingDay(date, today)
              const known = Number.isFinite(item.completeness_percent) && item.completeness_percent !== null
              const description = completenessTooltip(item, result?.total_meters ?? 0)
              return <div role="gridcell" key={date}>
                <button type="button" ref={element => { if (element) cells.current.set(date, element); else cells.current.delete(date) }}
                  className={`completeness-cell completeness-cell--${item.state}`}
                  style={known ? { '--completeness-intensity': `${8 + Math.max(0, Math.min(100, item.completeness_percent)) * .7}%` } : undefined}
                  data-date={date} data-state={item.state} data-percent={known ? item.completeness_percent : undefined}
                  tabIndex={activeDate === date ? 0 : -1} aria-label={description.join('. ')} aria-describedby={tooltip?.date === date ? tooltipId : undefined}
                  onMouseEnter={event => showTooltip(event, item)} onMouseLeave={() => setTooltip(null)}
                  onFocus={event => { setFocused(date); showTooltip(event, item) }} onBlur={() => setTooltip(null)}
                  onClick={event => showTooltip(event, item)} onKeyDown={event => handleKey(event, date)} />
              </div>
            })}
          </div>)}
        </div>
      </div>
    </div>
    <div className="completeness-legend"><span>0%</span><span className="completeness-scale" aria-hidden="true" /><span>100%</span><span className="completeness-legend__unknown" aria-hidden="true" /><span>Нет оценки</span>
      <span className="completeness-info" tabIndex={0} aria-label="Среднее от суточного эталона по текущему справочнику электросчётчиков. Нули и NULL исключены из пригодных показаний." title="Среднее от эталона · текущий состав электросчётчиков · 0 и NULL не учитываются">i</span>
      <button type="button" className="completeness-retry" onClick={refreshHistory} disabled={pending} aria-label="Перепроверить историю полноты" title="Перепроверить историю выбранного года">↻</button>
    </div>
    {tooltip && <div id={tooltipId} role="tooltip" className="completeness-tooltip" style={{ left: tooltip.left, top: tooltip.top, transform: tooltip.above ? 'translateY(calc(-100% - 32px))' : undefined }}>{completenessTooltip(point, result?.total_meters ?? 0).map((line, index) => <div key={index}>{line}</div>)}</div>}
  </>
}

export default function DeviceCompletenessCalendar() {
  const currentYear = Number(moscowToday().slice(0, 4))
  const [year, setYear] = useState(currentYear)
  const [draft, setDraft] = useState(String(currentYear))

  function selectYear(value) {
    if (!Number.isInteger(value) || value < 2 || value > currentYear) { setDraft(String(year)); return }
    setYear(value)
    setDraft(String(value))
  }

  return <article className="energy-panel completeness-panel" aria-labelledby="completeness-title">
    <div className="energy-panel__head compact completeness-heading">
      <h2 id="completeness-title">Полнота данных датчиков</h2>
      <div className="completeness-year">
        <button type="button" aria-label="Предыдущий год полноты" disabled={year <= 2} onClick={() => selectYear(year - 1)}>‹</button>
        <input type="number" min={2} max={currentYear} step={1} aria-label="Год полноты данных" value={draft} onChange={event => setDraft(event.target.value)} onBlur={() => selectYear(Number(draft))} onKeyDown={event => { if (event.key === 'Enter') { selectYear(Number(draft)); event.currentTarget.blur() } }} />
        <button type="button" aria-label="Следующий год полноты" disabled={year >= currentYear} onClick={() => selectYear(year + 1)}>›</button>
      </div>
    </div>
    <CalendarYear key={year} year={year} />
  </article>
}
