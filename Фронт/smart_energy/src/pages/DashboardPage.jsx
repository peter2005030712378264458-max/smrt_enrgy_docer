import { useEffect, useMemo, useRef, useState } from 'react'
import { Outlet } from 'react-router'
import { getDashboardFilters } from '../features/dashboard/api/dashboardApi.js'
import { getPeriodComparison } from '../features/analytics/api/analyticsApi.js'
import {
  buildAvailableDates,
  buildDashboardParams,
  buildDefaultAnalyticsPeriods,
  getDeviceLabel,
  normalizeFilters,
  validateAnalyticsPeriods,
} from './dashboard/dashboardUtils.js'

function DashboardPage() {
  const [filters, setFilters] = useState(null)
  const [selectedDataName, setSelectedDataName] = useState('all')
  const [selectedRoom, setSelectedRoom] = useState('all')
  const [selectedConsumerClass, setSelectedConsumerClass] = useState('all')
  const [period, setPeriod] = useState('24h')
  const [selectedDate, setSelectedDate] = useState('')
  const [analyticsPeriod1From, setAnalyticsPeriod1From] = useState('')
  const [analyticsPeriod1To, setAnalyticsPeriod1To] = useState('')
  const [analyticsPeriod2From, setAnalyticsPeriod2From] = useState('')
  const [analyticsPeriod2To, setAnalyticsPeriod2To] = useState('')
  const [analyticsAlpha, setAnalyticsAlpha] = useState('0.05')
  const [analyticsAlternative, setAnalyticsAlternative] = useState('two_sided')
  const [analyticsResult, setAnalyticsResult] = useState(null)
  const [analyticsLoading, setAnalyticsLoading] = useState(false)
  const [analyticsError, setAnalyticsError] = useState('')
  const analyticsRequest = useRef(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  useEffect(() => () => analyticsRequest.current?.abort(), [])
  const availableDates = useMemo(() => buildAvailableDates(filters?.date_range), [filters?.date_range])
  const queryParams = useMemo(() => buildDashboardParams({ selectedDataName, selectedRoom, selectedConsumerClass, period, dateRange: filters?.date_range, selectedDate }), [filters?.date_range, period, selectedConsumerClass, selectedDataName, selectedDate, selectedRoom])
  const selectedDeviceLabel = selectedDataName === 'all' ? 'Все счетчики' : getDeviceLabel(filters?.devices.find((device) => device.data_name === selectedDataName), selectedDataName)

  useEffect(() => {
    let active = true
    async function loadFilters() {
      try {
        const nextFilters = await getDashboardFilters()
        if (active) {
          setFilters(normalizeFilters(nextFilters))
          setSelectedDate(buildAvailableDates(nextFilters.date_range).at(-1) ?? '')
          setLoading(false)
          setError('')
        }
      } catch (requestError) {
        if (active) {
          setError(requestError.message)
          setLoading(false)
        }
      }
    }
    loadFilters()
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (period !== 'all' && availableDates.length && (!selectedDate || !availableDates.includes(selectedDate))) setSelectedDate(availableDates.at(-1))
  }, [availableDates, period, selectedDate])

  useEffect(() => {
    if (analyticsPeriod1From || analyticsPeriod1To || analyticsPeriod2From || analyticsPeriod2To) return
    const defaultPeriods = buildDefaultAnalyticsPeriods(availableDates)
    if (!defaultPeriods) return
    setAnalyticsPeriod1From(defaultPeriods.period1From)
    setAnalyticsPeriod1To(defaultPeriods.period1To)
    setAnalyticsPeriod2From(defaultPeriods.period2From)
    setAnalyticsPeriod2To(defaultPeriods.period2To)
  }, [analyticsPeriod1From, analyticsPeriod1To, analyticsPeriod2From, analyticsPeriod2To, availableDates])

  function resetDependentFilters(nextDataName) {
    setSelectedDataName(nextDataName)
    if (nextDataName !== 'all') {
      setSelectedRoom('all')
      setSelectedConsumerClass('all')
    }
  }

  async function handleAnalyticsCompare(event) {
    event.preventDefault()
    const validationError = validateAnalyticsPeriods({ period1From: analyticsPeriod1From, period1To: analyticsPeriod1To, period2From: analyticsPeriod2From, period2To: analyticsPeriod2To })
    if (validationError) {
      setAnalyticsError(validationError)
      return
    }
    analyticsRequest.current?.abort()
    const request = new AbortController()
    analyticsRequest.current = request
    setAnalyticsLoading(true)
    setAnalyticsError('')
    try {
      const result = await getPeriodComparison({
        period1_from: analyticsPeriod1From,
        period1_to: analyticsPeriod1To,
        period2_from: analyticsPeriod2From,
        period2_to: analyticsPeriod2To,
        alpha: analyticsAlpha,
        alternative: analyticsAlternative,
        data_name: selectedDataName,
        room: selectedRoom,
        consumer_class: selectedConsumerClass,
        include_snapshot: 1,
      }, request.signal)
      if (!request.signal.aborted) setAnalyticsResult(result)
    } catch (requestError) {
      if (!request.signal.aborted) setAnalyticsError(requestError.message)
    } finally {
      if (!request.signal.aborted) setAnalyticsLoading(false)
      if (analyticsRequest.current === request) analyticsRequest.current = null
    }
  }

  function loadSavedAnalyticsSettings(parameters) {
    analyticsRequest.current?.abort()
    setAnalyticsLoading(false)
    setAnalyticsResult(null)
    setAnalyticsPeriod1From(parameters.period_1.date_from)
    setAnalyticsPeriod1To(parameters.period_1.date_to)
    setAnalyticsPeriod2From(parameters.period_2.date_from)
    setAnalyticsPeriod2To(parameters.period_2.date_to)
    setAnalyticsAlpha(parameters.alpha === 0.1 ? '0.10' : String(parameters.alpha))
    setAnalyticsAlternative(parameters.alternative)

    const savedFilters = parameters.filters ?? {}
    const missing = []
    function restoreFilter(field, options, label) {
      const value = savedFilters[field]
      if (!value || value === 'all') return 'all'
      if (options?.some((option) => option[field] === value)) return value
      missing.push(`${label} «${value}»`)
      return 'all'
    }

    setSelectedDataName(restoreFilter('data_name', filters?.devices, 'счётчик'))
    setSelectedRoom(restoreFilter('room', filters?.rooms, 'помещение'))
    setSelectedConsumerClass(restoreFilter('consumer_class', filters?.consumer_classes, 'класс'))
    if (savedFilters.building) missing.push(`здание «${savedFilters.building}»`)
    if (savedFilters.floor) missing.push(`этаж «${savedFilters.floor}»`)
    setAnalyticsError(missing.length
      ? `Сохранённые фильтры недоступны (${missing.join(', ')}). Проверьте выбор счётчика и помещения перед новым тестом.`
      : '')
  }

  const pageContext = {
    filters,
    selectedDataName, selectedRoom, selectedConsumerClass, period, selectedDate, availableDates, selectedDeviceLabel, queryParams,
    analyticsPeriod1From, analyticsPeriod1To, analyticsPeriod2From, analyticsPeriod2To, analyticsAlpha, analyticsAlternative, analyticsResult, analyticsLoading, analyticsError,
    resetDependentFilters, setSelectedDataName, setSelectedRoom, setSelectedConsumerClass, setPeriod, setSelectedDate,
    setAnalyticsPeriod1From, setAnalyticsPeriod1To, setAnalyticsPeriod2From, setAnalyticsPeriod2To, setAnalyticsAlpha, setAnalyticsAlternative, handleAnalyticsCompare, loadSavedAnalyticsSettings,
  }

  return (
    <div aria-busy={loading}>
      {error && <div className="energy-alert" role="alert">{error}</div>}
      <Outlet context={pageContext} />
    </div>
  )
}

export default DashboardPage
