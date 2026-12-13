import AppLayout from './AppLayout.jsx'
import AuthPage from '../pages/AuthPage.jsx'
import DashboardPage from '../pages/DashboardPage.jsx'
import AnalyticsPage from '../pages/dashboard/AnalyticsPage.jsx'
import ConnectionsPage from '../pages/dashboard/ConnectionsPage.jsx'
import DashboardOverviewPage from '../pages/dashboard/DashboardOverviewPage.jsx'
import AggregationPage from '../pages/aggregation/AggregationPage.jsx'
import NotificationsPage from '../pages/notifications/NotificationsPage.jsx'
import { Route, Routes } from 'react-router'
import { ROUTES } from './routes.js'

function App() {
  return (
    <Routes>
      <Route element={<AuthPage />}>
        <Route element={<AppLayout />}>
          <Route path={ROUTES.aggregation} element={<AggregationPage />} />
          <Route path={ROUTES.notifications} element={<NotificationsPage />} />
          <Route element={<DashboardPage />}>
            <Route path={ROUTES.dashboard} element={<DashboardOverviewPage />} />
            <Route path={ROUTES.connections} element={<ConnectionsPage />} />
            <Route path={ROUTES.analytics} element={<AnalyticsPage />} />
          </Route>
        </Route>
      </Route>
      <Route path="*" element={<AuthPage />} />
    </Routes>
  )
}

export default App
