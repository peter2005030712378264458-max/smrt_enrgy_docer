from django.urls import path

from .analytics_views import PeriodComparisonView
from .availability_views import DeviceAvailabilityView
from .completeness_views import DeviceCompletenessView
from .correlation_views import CorrelationMatrixView, CorrelationMetersView
from .dashboard_views import (
    DashboardDeviceDetailView,
    DashboardFiltersView,
    DashboardRoomLoadsView,
    DashboardSummaryView,
    DashboardTimeseriesView,
    DashboardTopDevicesView,
    DashboardWeekdayHeatmapView,
)
from .saved_result_views import SavedResultDetailView, SavedResultListView


urlpatterns = [
    path('dashboard/device-completeness/', DeviceCompletenessView.as_view(), name='device-completeness'),
    path('dashboard/device-availability/', DeviceAvailabilityView.as_view(), name='device-availability'),
    path("analytics/period-comparison/", PeriodComparisonView.as_view(), name="analytics-period-comparison"),
    path("analytics/correlation-meters/", CorrelationMetersView.as_view(), name="analytics-correlation-meters"),
    path("analytics/correlation-matrix/", CorrelationMatrixView.as_view(), name="analytics-correlation-matrix"),
    path("analytics/saved-results/", SavedResultListView.as_view(), name="analytics-saved-results"),
    path("analytics/saved-results/<int:result_id>/", SavedResultDetailView.as_view(), name="analytics-saved-result"),
    path("dashboard/filters/", DashboardFiltersView.as_view(), name="dashboard-filters"),
    path("dashboard/summary/", DashboardSummaryView.as_view(), name="dashboard-summary"),
    path("dashboard/timeseries/", DashboardTimeseriesView.as_view(), name="dashboard-timeseries"),
    path("dashboard/top-devices/", DashboardTopDevicesView.as_view(), name="dashboard-top-devices"),
    path("dashboard/room-loads/", DashboardRoomLoadsView.as_view(), name="dashboard-room-loads"),
    path("dashboard/weekday-heatmap/", DashboardWeekdayHeatmapView.as_view(), name="dashboard-weekday-heatmap"),
    path("dashboard/devices/<str:data_name>/", DashboardDeviceDetailView.as_view(), name="dashboard-device-detail"),
]
