from datetime import datetime, timedelta, timezone
from decimal import Decimal
from math import sqrt
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas.correlation_matrix import month_bounds
from app.services.correlation_matrix import calculate_matrix


def _series(*values):
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    return {start + timedelta(hours=i): Decimal(value) for i, value in enumerate(values) if value is not None}


@pytest.mark.parametrize("method", ["pearson", "spearman"])
def test_matrix_reflects_sign_and_preserves_measured_zero(method):
    rows = calculate_matrix([_series(0, 1, 2, 3), _series(9, 6, 3, 0), _series(1, 0, 0, 1)], method)

    assert [rows[i][i].coefficient for i in range(3)] == [1, 1, 1]
    assert rows[0][1].coefficient == pytest.approx(-1)
    assert rows[0][2].coefficient == pytest.approx(0, abs=1e-15)
    assert rows[0][1].observations == rows[0][2].observations == 4
    assert all(rows[i][j] == rows[j][i] for i in range(3) for j in range(3))


def test_nonlinear_monotone_series_distinguishes_the_two_methods():
    series = [_series(0, 1, 2, 3), _series(0, 1, 4, 9)]

    assert calculate_matrix(series, "pearson")[0][1].coefficient == pytest.approx(15 / sqrt(245))
    assert calculate_matrix(series, "spearman")[0][1].coefficient == pytest.approx(1)


def test_spearman_ranks_ties_on_each_pairs_shared_hours():
    series = [_series(1, "1.5", 2, 2, 4), _series(1, None, 2, 3, 4)]
    rows = calculate_matrix(series, "spearman")

    assert rows[0][0].observations == 5
    assert rows[0][1].observations == 4
    assert rows[0][1].coefficient == pytest.approx(sqrt(0.9))


@pytest.mark.parametrize("method", ["pearson", "spearman"])
def test_missing_hours_and_constant_overlap_have_different_reasons(method):
    series = [_series(0, 0, 0, 1), _series(1, 2, 3), _series(None, None, 2, 3), {}]
    rows = calculate_matrix(series, method)

    assert rows[0][0].coefficient == 1
    assert rows[0][1].model_dump() == {"coefficient": None, "observations": 3, "reason": "constant_series"}
    assert rows[0][2].model_dump() == {"coefficient": None, "observations": 2, "reason": "insufficient_overlap"}
    assert rows[0][3].model_dump() == {"coefficient": None, "observations": 0, "reason": "insufficient_overlap"}


def test_pearson_preserves_small_differences_in_decimal_readings():
    series = [_series("10000000000000000.001", "10000000000000000.002", "10000000000000000.003"),
              _series(1, 2, 3)]

    assert calculate_matrix(series, "pearson")[0][1].coefficient == pytest.approx(1)


def test_moscow_month_boundaries_go_to_the_next_year():
    start, end = month_bounds("2026-12")

    assert start.astimezone(timezone.utc).isoformat() == "2026-11-30T21:00:00+00:00"
    assert end.astimezone(timezone.utc).isoformat() == "2026-12-31T21:00:00+00:00"


@pytest.mark.parametrize("invalid", [
    {"month": "2026-2"}, {"month": "0000-02"}, {"month": "9999-12"},
    {"method": "kendall"}, {"metric": "unknown"}, {"data_names": ["A", "A"]},
    {"data_names": [str(i) for i in range(21)]},
])
def test_internal_route_validates_requests_before_reading(invalid):
    payload = {"month": "2026-10", "method": "pearson", "data_names": ["A", "B"], **invalid}
    with patch("app.core.security.get_settings", return_value=SimpleNamespace(internal_token="test-token")):
        response = TestClient(app).post(
            "/internal/analytics/correlation-matrix", json=payload, headers={"X-Internal-Token": "test-token"},
        )

    assert response.status_code == 422


def test_internal_route_requires_configured_token():
    with patch("app.core.security.get_settings", return_value=SimpleNamespace(internal_token="test-token")):
        response = TestClient(app).post(
            "/internal/analytics/correlation-matrix",
            json={"month": "2026-10", "method": "pearson", "data_names": ["A", "B"]},
        )

    assert response.status_code == 401
