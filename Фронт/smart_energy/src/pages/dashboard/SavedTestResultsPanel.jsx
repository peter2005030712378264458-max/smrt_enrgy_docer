import { useEffect, useRef, useState } from 'react'
import { getSavedTestResult, getSavedTestResults, saveTestResult } from '../../features/analytics/api/analyticsApi.js'
import { formatDateTime } from './dashboardUtils.js'

export function SaveTestResult({ candidate }) {
  const [name, setName] = useState('')
  const [saving, setSaving] = useState(false)
  const [savedName, setSavedName] = useState('')
  const [error, setError] = useState('')
  const pending = useRef(null)

  useEffect(() => () => pending.current?.abort(), [])

  async function save(event) {
    event.preventDefault()
    if (!name.trim() || saving) return
    const request = new AbortController()
    pending.current = request
    setSaving(true)
    setSavedName('')
    setError('')
    try {
      const entry = await saveTestResult({ name: name.trim(), snapshot: candidate.snapshot }, request.signal)
      if (!request.signal.aborted) setSavedName(entry.name)
    } catch (requestError) {
      if (!request.signal.aborted) setError(requestError.message)
    } finally {
      if (!request.signal.aborted) setSaving(false)
      if (pending.current === request) pending.current = null
    }
  }

  return (
    <form className="energy-panel analytics-save-form" onSubmit={save} aria-busy={saving}>
      <div className="energy-analysis-actions">
        <label className="energy-control">
          <span>Имя результата</span>
          <input value={name} onChange={(event) => setName(event.target.value)} maxLength={120} required />
        </label>
        <button className="energy-ghost-button" type="submit" disabled={saving || !name.trim()}>{saving ? 'Сохраняем…' : 'Сохранить результат'}</button>
      </div>
      {savedName ? <p role="status">Сохранено «{savedName}»</p> : null}
      {error ? <p className="energy-alert" role="alert">{error}</p> : null}
    </form>
  )
}

export default function SavedTestResultsPanel({ renderResult, onLoadSettings, settingsReady }) {
  const [page, setPage] = useState(1)
  const [loadedPage, setLoadedPage] = useState(null)
  const [opened, setOpened] = useState(null)
  const [opening, setOpening] = useState(false)
  const [detailError, setDetailError] = useState('')
  const pending = useRef(null)

  useEffect(() => {
    const request = new AbortController()
    getSavedTestResults(page, request.signal).then((data) => {
      if (!request.signal.aborted) setLoadedPage({ page, data })
    }).catch((error) => {
      if (!request.signal.aborted) setLoadedPage({ page, error: error.message })
    })
    return () => request.abort()
  }, [page])

  useEffect(() => () => pending.current?.abort(), [])

  async function read(id, loadSettings) {
    pending.current?.abort()
    const request = new AbortController()
    pending.current = request
    setOpening(true)
    setDetailError('')
    try {
      const entry = await getSavedTestResult(id, request.signal)
      if (request.signal.aborted) return
      if (loadSettings) onLoadSettings(entry.parameters)
      else setOpened(entry)
    } catch (error) {
      if (!request.signal.aborted) setDetailError(error.message)
    } finally {
      if (!request.signal.aborted) setOpening(false)
      if (pending.current === request) pending.current = null
    }
  }

  const current = loadedPage?.page === page ? loadedPage : null
  const data = current?.data
  return (
    <div className="analytics-panel-stack">
      <section className="energy-panel" aria-busy={!current || opening}>
        <div className="energy-panel__head compact"><h2>Личные результаты Z-тестов</h2></div>
        {!current ? <p role="status">Загружаем результаты…</p> : null}
        {current?.error ? <p className="energy-alert" role="alert">{current.error}</p> : null}
        {data?.results.length === 0 ? <p className="analytics-meta">Сохранённых результатов пока нет</p> : null}
        {data?.results.length ? (
          <ul className="analytics-saved-list">
            {data.results.map(({ id, name, calculated_at: calculatedAt }) => (
              <li key={id}>
                <div><strong>{name}</strong><div className="analytics-meta">{formatDateTime(calculatedAt)}</div></div>
                <div className="analytics-saved-actions">
                  <button className="energy-ghost-button" type="button" onClick={() => read(id, false)}>Открыть результат</button>
                  <button className="energy-ghost-button" type="button" disabled={!settingsReady} onClick={() => read(id, true)}>Загрузить настройки</button>
                </div>
              </li>
            ))}
          </ul>
        ) : null}
        {data?.previous || data?.next ? (
          <nav className="analytics-saved-actions" aria-label="Страницы сохранённых результатов">
            <button className="energy-ghost-button" type="button" disabled={!data.previous} onClick={() => setPage(page - 1)}>Назад</button>
            <span>Страница {page}</span>
            <button className="energy-ghost-button" type="button" disabled={!data.next} onClick={() => setPage(page + 1)}>Далее</button>
          </nav>
        ) : null}
        {opening ? <p role="status">Открываем результат…</p> : null}
        {detailError ? <p className="energy-alert" role="alert">{detailError}</p> : null}
      </section>
      {opened ? (
        <section className="energy-panel">
          <div className="energy-panel__head compact"><h2>{opened.name}</h2></div>
          {renderResult(opened)}
        </section>
      ) : null}
    </div>
  )
}
