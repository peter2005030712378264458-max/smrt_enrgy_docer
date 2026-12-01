import { useEffect, useRef, useState } from 'react'
import { getCorrelationMatrix, getCorrelationMeters } from '../../features/analytics/api/analyticsApi.js'
import { formatNumber } from './dashboardUtils.js'

const METHODS = { pearson: 'Пирсон', spearman: 'Спирмен' }
const METRICS = {
  auto: 'Автовыбор по данным',
  energy_kwh: 'Полная энергия за час, кВт·ч',
  available_energy_kwh: 'Доступная энергия за час, кВт·ч',
  active_power_w_avg: 'Средняя активная мощность за час, кВт',
}
const REASONS = { insufficient_overlap: 'Мало общих часов', constant_series: 'Постоянный ряд' }
const METER_LIMIT = 20
const MONTH_FORMAT = new Intl.DateTimeFormat('ru-RU', { month: 'long', year: 'numeric', timeZone: 'Europe/Moscow' })

export default function CorrelationMatrixPanel({ defaultMonth }) {
  const [month, setMonth] = useState(defaultMonth)
  const [method, setMethod] = useState('pearson')
  const [metric, setMetric] = useState('auto')
  const [meterIds, setMeterIds] = useState([])
  const [search, setSearch] = useState('')
  const [catalog, setCatalog] = useState(null)
  const [catalogError, setCatalogError] = useState('')
  const [result, setResult] = useState(null)
  const [calculating, setCalculating] = useState(false)
  const [calculationError, setCalculationError] = useState('')
  const pending = useRef(null)

  useEffect(() => {
    const request = new AbortController()
    getCorrelationMeters(request.signal).then(({ meters }) => {
      if (!request.signal.aborted) setCatalog(meters)
    }).catch((error) => {
      if (!request.signal.aborted) setCatalogError(error.message)
    })
    return () => {
      request.abort()
      pending.current?.abort()
    }
  }, [])

  function changeSelection() {
    pending.current?.abort()
    setResult(null)
    setCalculationError('')
    setCalculating(false)
  }

  function toggleMeter(id) {
    changeSelection()
    setMeterIds((current) => current.includes(id) ? current.filter((item) => item !== id) : [...current, id])
  }

  function clearMeters() {
    changeSelection()
    setMeterIds([])
  }

  async function calculate(event) {
    event.preventDefault()
    if (!month || meterIds.length < 2 || meterIds.length > METER_LIMIT) return
    changeSelection()
    const request = new AbortController()
    pending.current = request
    setCalculating(true)
    try {
      const matrix = await getCorrelationMatrix({ month, method, metric, meter_ids: meterIds }, request.signal)
      if (!request.signal.aborted) setResult(matrix)
    } catch (error) {
      if (!request.signal.aborted) setCalculationError(error.message)
    } finally {
      if (!request.signal.aborted) setCalculating(false)
      if (pending.current === request) pending.current = null
    }
  }

  const visibleMeters = catalog?.filter(({ label }) => label.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase())) ?? []

  return (
    <div className="analytics-panel-stack">
      <form className="energy-panel analytics-matrix-form" onSubmit={calculate} aria-busy={calculating}>
        <div className="energy-panel__head compact"><h2>Матрица корреляций</h2></div>
        <div className="energy-analysis-actions">
          <label className="energy-control">
            <span>Календарный месяц</span>
            <input type="month" value={month} onChange={(event) => { changeSelection(); setMonth(event.target.value) }} required />
          </label>
          <label className="energy-control">
            <span>Метод</span>
            <select value={method} onChange={(event) => { changeSelection(); setMethod(event.target.value) }}>
              {Object.entries(METHODS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label className="energy-control">
            <span>Показатель</span>
            <select value={metric} onChange={(event) => { changeSelection(); setMetric(event.target.value) }}>
              {Object.entries(METRICS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
        </div>
        <fieldset className="analytics-meters">
          <legend>Электросчётчики</legend>
          <div className="analytics-meter-picker">
            <label className="energy-control">
              <span>Поиск по названию</span>
              <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} />
            </label>
            <span className="analytics-meta" role="status">Выбрано {meterIds.length} из {METER_LIMIT}. Минимум 2</span>
            <button type="button" className="energy-ghost-button" disabled={!meterIds.length} onClick={clearMeters}>
              Снять выбор
            </button>
          </div>
          {catalogError ? <p className="energy-alert" role="alert">{catalogError}</p> : null}
          {!catalog && !catalogError ? <p role="status">Загружаем электросчётчики…</p> : null}
          {catalog && !visibleMeters.length ? <p className="analytics-meta">Электросчётчики не найдены</p> : null}
          {visibleMeters.length ? (
            <div className="analytics-meter-list">
              {visibleMeters.map(({ id, label }) => (
                <label className="analytics-meter-option" key={id}>
                  <input type="checkbox" checked={meterIds.includes(id)}
                    disabled={meterIds.length === METER_LIMIT && !meterIds.includes(id)} onChange={() => toggleMeter(id)} />
                  <span>{label}</span>
                </label>
              ))}
            </div>
          ) : null}
        </fieldset>
        <button className="energy-ghost-button analytics-action" type="submit" disabled={calculating || !month || meterIds.length < 2}>
          {calculating ? 'Считаем…' : 'Построить матрицу'}
        </button>
      </form>
      {calculating ? <p className="analytics-meta" role="status">Рассчитываем корреляции по часовым агрегатам</p> : null}
      {calculationError ? <div className="energy-alert" role="alert">{calculationError}</div> : null}
      {result ? <CorrelationTable result={result} /> : null}
    </div>
  )
}

function CorrelationTable({ result }) {
  const month = MONTH_FORMAT.format(new Date(`${result.month}-15T12:00:00Z`))
  const pairCount = result.cells.length * (result.cells.length - 1) / 2
  const definedPairs = result.cells.reduce((count, row, i) => (
    count + row.slice(i + 1).filter((cell) => cell.coefficient !== null).length
  ), 0)
  return (
    <section className="energy-panel analytics-matrix-result">
      <div className="energy-panel__head compact">
        <div>
          <h2>Корреляции за {month}</h2>
          <p>{METHODS[result.method]} · {METRICS[result.metric]} · Рассчитано {definedPairs} из {pairCount} пар</p>
        </div>
        <div className="analytics-matrix-scale" role="img" aria-label="Шкала корреляции от −1 до +1">
          <div className="analytics-matrix-scale__gradient" />
          <div className="analytics-matrix-scale__labels"><span>−1</span><span>0</span><span>+1</span></div>
        </div>
      </div>
      {result.metric === 'available_energy_kwh' ? (
        <p className="analytics-meta">{result.requested_metric === 'auto' ? 'Полной энергии для пар не хватило. ' : ''}Учтена энергия за измеренные участки часа.</p>
      ) : null}
      {result.requested_metric === 'auto' && result.metric === 'active_power_w_avg' ? (
        <p className="analytics-meta">Данных об энергии для пар не хватило. Использована средняя мощность по имеющимся измерениям.</p>
      ) : null}
      {!definedPairs ? (
        <p className="analytics-meta">Выберите другие счётчики или месяц. Для коэффициента нужны минимум три общих часа и изменяющиеся значения у обоих счётчиков.</p>
      ) : null}
      <div className="analytics-matrix-scroll" role="region" tabIndex={0} aria-label="Матрица корреляций по электросчётчикам">
        <table className="analytics-matrix" aria-label="Коэффициенты и число общих часов">
          <thead><tr><th scope="col">Счётчик</th>{result.meters.map(({ id, label }) => <th key={id} scope="col">{label}</th>)}</tr></thead>
          <tbody>
            {result.meters.map(({ id, label }, rowIndex) => (
              <tr key={id}>
                <th scope="row">{label}</th>
                {result.cells[rowIndex].map(({ coefficient, observations, reason }, columnIndex) => {
                  const sign = coefficient === null ? 'missing' : coefficient > 0 ? 'positive' : coefficient < 0 ? 'negative' : 'neutral'
                  const tone = `${Math.abs(coefficient ?? 0) * 100}%`
                  return (
                    <td key={result.meters[columnIndex].id}>
                      <span className={`analytics-matrix-cell analytics-matrix-cell--${sign}`} style={{ '--cell-tone': tone }}>
                        <strong>{coefficient === 0 ? '0' : formatNumber(coefficient, 3)}</strong>
                        <small title="Общие часы">{observations} ч</small>
                        {reason ? <small>{REASONS[reason]}</small> : null}
                      </span>
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}
