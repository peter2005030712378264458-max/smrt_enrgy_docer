from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APIClient

from .analytics_client import AnalyticsServiceUnavailable


MATRIX = "/api/consumption/analytics/correlation-matrix/"
METERS = "/api/consumption/analytics/correlation-meters/"
PAYLOAD = {"month": "2026-12", "method": "spearman", "meter_ids": ["2", "1"]}
DIRECTORY = [{"id": "1", "data_name": "Meter A"}, {"id": "2", "data_name": "Meter B"}]


class CorrelationViewsTests(SimpleTestCase):
    def setUp(self):
        self.client = APIClient()

    def authenticate(self):
        self.client.force_authenticate(user=SimpleNamespace(is_authenticated=True, is_staff=False))

    def test_both_routes_require_authentication(self):
        self.assertEqual(self.client.get(METERS).status_code, 401)
        self.assertEqual(self.client.post(MATRIX, PAYLOAD, format="json").status_code, 401)

    @patch("apps.consumption.correlation_views._electrical_meters", return_value=DIRECTORY)
    def test_catalog_is_available_to_ordinary_users(self, _meters):
        self.authenticate()
        response = self.client.get(METERS)
        self.assertEqual(response.json()["meters"], [{"id": "1", "label": "Meter A"}, {"id": "2", "label": "Meter B"}])

    @patch("apps.consumption.correlation_views._electrical_meters")
    def test_invalid_selection_never_reads_directory(self, meters):
        self.authenticate()
        for invalid in ({"month": "2026-13"}, {"month": "9999-12"}, {"method": "other"}, {"metric": "other"},
                        {"meter_ids": ["1"]}, {"meter_ids": ["1", "1"]}, {"meter_ids": ["1", {}]},
                        {"meter_ids": [str(i) for i in range(21)]}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.post(MATRIX, {**PAYLOAD, **invalid}, format="json").status_code, 400)
        meters.assert_not_called()

    @patch("apps.consumption.correlation_views._electrical_meters", return_value=DIRECTORY)
    @patch("apps.consumption.correlation_views.request_correlation_matrix")
    def test_unknown_and_ambiguous_meters_are_not_sent_to_fastapi(self, matrix, meters):
        self.authenticate()
        response = self.client.post(MATRIX, {**PAYLOAD, "meter_ids": ["1", "3"]}, format="json")
        self.assertEqual(response.status_code, 400)
        meters.return_value = [*DIRECTORY, {"id": "3", "data_name": "Meter A"}]
        response = self.client.post(MATRIX, PAYLOAD, format="json")
        self.assertEqual(response.status_code, 400)
        matrix.assert_not_called()

    @patch("apps.consumption.correlation_views._electrical_meters", return_value=DIRECTORY)
    @patch("apps.consumption.correlation_views.request_correlation_matrix")
    def test_ordered_scope_and_cell_counts_survive_gateway(self, matrix, _meters):
        self.authenticate()
        complete = {"coefficient": 1.0, "observations": 3, "reason": None}
        empty = {"coefficient": None, "observations": 2, "reason": "insufficient_overlap"}
        matrix.return_value = {
            "month": "2026-12", "method": "spearman", "data_names": ["Meter B", "Meter A"],
            "start_at": "2026-12-01T00:00:00+03:00", "end_at": "2027-01-01T00:00:00+03:00",
            "metric": "energy_kwh", "unit": "kWh", "cells": [[complete, empty], [empty, complete]],
        }
        response = self.client.post(MATRIX, PAYLOAD, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.json()["meters"]], ["2", "1"])
        self.assertEqual(response.json()["cells"][0][1], empty)
        matrix.assert_called_once_with({"month": "2026-12", "method": "spearman", "data_names": ["Meter B", "Meter A"]})

    @patch("apps.consumption.correlation_views._electrical_meters", return_value=DIRECTORY)
    @patch("apps.consumption.correlation_views.request_correlation_matrix", side_effect=AnalyticsServiceUnavailable)
    def test_service_failure_returns_503(self, _matrix, _meters):
        self.authenticate()
        self.assertEqual(self.client.post(MATRIX, PAYLOAD, format="json").status_code, 503)
