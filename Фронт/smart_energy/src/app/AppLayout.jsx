import { useEffect, useState } from 'react'
import { NavLink, Outlet, useMatch, useOutletContext } from 'react-router'
import { ROUTES } from './routes.js'
import ThemeToggle from '../shared/theme/ThemeToggle.jsx'
import { aggregationRequest } from '../features/aggregation/api/aggregationApi.js'
import '../dashboard.css'

const NAV_ITEMS = [
  { id: 'dashboard', label: 'Дашборд', path: ROUTES.dashboard },
  { id: 'links', label: 'Связи', path: ROUTES.connections },
  { id: 'analytics', label: 'Аналитика', path: ROUTES.analytics },
  { id: 'aggregation', label: 'Источники и агрегации', path: ROUTES.aggregation },
  { id: 'notifications', label: 'Уведомления', path: ROUTES.notifications },
]

function getUserName(currentUser) {
  const fullName = [currentUser?.first_name, currentUser?.last_name].filter(Boolean).join(' ')
  return fullName || currentUser?.email || 'Пользователь'
}

function getUserInitials(name) {
  return name.split(' ').filter(Boolean).map((part) => part[0]).join('').slice(0, 2).toUpperCase()
}

function SidebarIcon({ id }) {
  if (id === 'notifications') return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 10a7 7 0 0 1 14 0c0 5 2 5 2 7H3c0-2 2-2 2-7ZM10 20a2.5 2.5 0 0 0 4 0" /></svg>
  if (id === 'aggregation') return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><ellipse cx="12" cy="5.5" rx="8" ry="3" /><path d="M4 5.5v13c0 4 16 4 16 0v-13M4 12c0 4 16 4 16 0" /></svg>
  if (id === 'analytics') return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 19h16" /><path d="M6 16l4-5 4 3 4-7" /><path d="M18 7h-4M18 7v4" /></svg>
  if (id === 'links') return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M7 12h10M9 7h6M9 17h6" /><path d="M5 4h14v16H5z" /></svg>
  return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z" /></svg>
}

export default function AppLayout() {
  const { currentUser, onLogout, preview = false } = useOutletContext()
  const userName = getUserName(currentUser)
  const [canManageAggregation, setCanManageAggregation] = useState(false)
  const onAggregation = Boolean(useMatch(ROUTES.aggregation))

  useEffect(() => {
    // The management screen already checks capabilities before starting its polling.
    if (onAggregation) return
    let active = true
    aggregationRequest('capabilities').then(result => {
      if (active) setCanManageAggregation(result.can_manage)
    }).catch(() => {})
    return () => { active = false }
  }, [onAggregation])

  return (
    <main className="energy-dashboard">
      <div className="energy-dashboard__glow energy-dashboard__glow--left" aria-hidden="true" />
      <div className="energy-dashboard__glow energy-dashboard__glow--right" aria-hidden="true" />
      <div className="energy-shell">
        <aside className="energy-sidebar">
          <div className="energy-brand">
            <span className="energy-brand__mark" aria-hidden="true">
              <svg width="26" height="26" viewBox="0 0 24 24" fill="currentColor"><path d="M14 2 4 14h7l-1 8 10-13h-7z" /></svg>
            </span>
            <div className="energy-brand__title">Smart Energy Consumption</div>
          </div>
          <nav className="energy-nav" aria-label="Навигация">
            {NAV_ITEMS.filter(item => item.id !== 'aggregation' || canManageAggregation).map(item => (
              <NavLink className="energy-nav__item" key={item.id}
                to={{ pathname: item.path, search: preview && item.id !== 'aggregation' ? '?preview=1' : '' }}>
                <span className="energy-nav__icon"><SidebarIcon id={item.id} /></span>
                <span>{item.label}</span>
              </NavLink>
            ))}
          </nav>
          <div className="energy-sidebar__footer">
            <ThemeToggle />
            <button className="energy-user-card" type="button" onClick={onLogout} aria-label={`Выйти из аккаунта ${userName}`}><span className="energy-user-card__avatar">{getUserInitials(userName)}</span><span className="energy-user-card__meta"><strong>{userName}</strong><span>Выйти</span></span></button>
          </div>
        </aside>
        <section className="energy-main">
          <Outlet context={setCanManageAggregation} />
        </section>
      </div>
    </main>
  )
}
