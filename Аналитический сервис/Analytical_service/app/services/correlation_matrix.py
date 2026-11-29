from datetime import datetime, timezone
from decimal import Decimal
from statistics import correlation

from fastapi import HTTPException, status
from psycopg import Error, sql

from app.core.config import Settings, get_settings
from app.db.postgres import get_connection
from app.schemas.correlation_matrix import (
    CorrelationCell,
    CorrelationMatrixRequest,
    CorrelationMatrixResponse,
    CorrelationMethod,
    CorrelationMetric,
    month_bounds,
)


HourlySeries = dict[datetime, Decimal]
METRIC_PRIORITY: tuple[CorrelationMetric, ...] = ("energy_kwh", "available_energy_kwh", "active_power_w_avg")


def _average_ranks(values: list[Decimal]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and values[order[end]] == values[order[start]]:
            end += 1
        rank = (start + 1 + end) / 2
        for index in order[start:end]:
            ranks[index] = rank
        start = end
    return ranks


def _scaled_values(values: list[Decimal], low: Decimal, high: Decimal) -> list[float]:
    # Center and scale before converting from PostgreSQL numeric to binary floats.
    span = high - low
    return [float((value - low) / span) for value in values]


def _pair(left: HourlySeries, right: HourlySeries, method: CorrelationMethod) -> CorrelationCell:
    shared_hours = sorted(left.keys() & right.keys())
    count = len(shared_hours)
    if count < 3:
        return CorrelationCell(coefficient=None, observations=count, reason="insufficient_overlap")

    x = [left[hour] for hour in shared_hours]
    y = [right[hour] for hour in shared_hours]
    x_low, x_high = min(x), max(x)
    y_low, y_high = min(y), max(y)
    if x_low == x_high or y_low == y_high:
        return CorrelationCell(coefficient=None, observations=count, reason="constant_series")

    if left is right:
        coefficient = 1.0
    elif method == "spearman":
        coefficient = correlation(_average_ranks(x), _average_ranks(y))
    else:
        coefficient = correlation(_scaled_values(x, x_low, x_high), _scaled_values(y, y_low, y_high))

    # Floating point rounding can place a perfectly correlated pair just outside the range.
    return CorrelationCell(coefficient=min(1.0, max(-1.0, coefficient)), observations=count)


def calculate_matrix(series: list[HourlySeries], method: CorrelationMethod) -> list[list[CorrelationCell]]:
    rows: list[list[CorrelationCell]] = [[] for _ in series]
    for i, left in enumerate(series):
        for j in range(i, len(series)):
            cell = _pair(left, series[j], method)
            rows[i].append(cell)
            if i != j:
                rows[j].append(cell)
    return rows


def _select_matrix(series_by_metric, method):
    diagnostics = []
    for metric, series in series_by_metric.items():
        cells = calculate_matrix(list(series.values()), method)
        if any(cell.coefficient is not None for i, row in enumerate(cells) for cell in row[i + 1:]):
            return metric, cells
        support = sum(cell.observations for row in cells for cell in row)
        diagnostics.append((support, metric, cells))

    # Show the most informative observation counts when every coefficient between meters is undefined.
    _, metric, cells = max(diagnostics, key=lambda item: item[0])
    return metric, cells


def read_correlation_matrix(
    request: CorrelationMatrixRequest, settings: Settings | None = None,
) -> CorrelationMatrixResponse:
    settings = settings or get_settings()
    start, end = month_bounds(request.month)
    metrics = METRIC_PRIORITY if request.metric == "auto" else (request.metric,)
    series: dict[CorrelationMetric, dict[str, HourlySeries]] = {
        metric: {name: {} for name in request.data_names} for metric in metrics
    }
    query = sql.SQL("""
        SELECT sensor_name, bucket_start,
               CASE WHEN active_power_w_avg_count = points_count THEN energy_kwh END AS energy_kwh,
               available_energy_kwh,
               CASE WHEN active_power_w_avg_count BETWEEN 1 AND points_count
                    THEN active_power_w_avg / 1000.0 END AS active_power_w_avg
        FROM {hourly_table}
        WHERE bucket_start >= %s AND bucket_start < %s
          AND sensor_name = ANY(%s) AND points_count > 0
    """).format(hourly_table=sql.Identifier(*settings.hourly_table.split(".")))

    try:
        with get_connection(settings) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            readings = connection.execute(query, (start, end, request.data_names)).fetchall()
    except Error as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Не удалось прочитать часовые агрегаты для матрицы",
        ) from exc

    seen = set()
    for row in readings:
        name = row["sensor_name"]
        hour = row["bucket_start"].astimezone(timezone.utc)
        key = (name, hour)
        if key in seen:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="В часовых агрегатах есть повторяющиеся строки счётчика",
            )
        seen.add(key)
        for metric in metrics:
            value = row[metric]
            if value is not None and (reading := Decimal(value)).is_finite():
                series[metric][name][hour] = reading

    metric, cells = _select_matrix(series, request.method)
    return CorrelationMatrixResponse(
        month=request.month, method=request.method, start_at=start, end_at=end,
        data_names=request.data_names, metric=metric, unit="kW" if metric == "active_power_w_avg" else "kWh",
        cells=cells,
    )
