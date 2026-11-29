from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import SavedTestResult


RESULTS = "/api/consumption/analytics/saved-results/"
COMPARISON = "/api/consumption/analytics/period-comparison/"
PERIODS = {"period1_from": "2026-10-01", "period1_to": "2026-10-03",
           "period2_from": "2026-10-05", "period2_to": "2026-10-07"}
STATISTICS = {
    "z_statistic": -2.71, "z_critical": 1.96, "reject_null": True,
    "difference_mean_kw": -1.02, "alpha": 0.05, "alternative": "two_sided",
    "periods": [{"total_energy_kwh": None}, {"total_energy_kwh": 12}],
}


class SavedTestResultTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("owner@example.invalid")
        cls.other_user = users.create_user("other@example.invalid")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    @patch("apps.consumption.analytics_views.request_period_comparison", return_value=STATISTICS)
    @patch("apps.consumption.analytics_views.dashboard_queries._matching_data_names", return_value=["Meter A", "Meter B"])
    @patch("apps.consumption.analytics_views.dashboard_connection")
    def run_test(self, _connection, _matching, _calculate, **params):
        response = self.client.get(COMPARISON, {**PERIODS, "room": "К238", **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_saving_uses_the_completed_run_and_is_idempotent(self):
        executed = self.run_test(include_snapshot="1")
        self.assertFalse(SavedTestResult.objects.exists())
        request_data = {"name": "Базовый тест", "snapshot": executed["save_candidate"]["snapshot"]}

        first = self.client.post(RESULTS, {**request_data, "result": {"z_statistic": 42}}, format="json")
        self.assertEqual(first.status_code, 201)
        second = self.client.post(RESULTS, request_data, format="json")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(SavedTestResult.objects.count(), 1)
        self.assertEqual(first.json()["result"], STATISTICS)
        self.assertEqual(first.json()["parameters"], executed["save_candidate"]["parameters"])
        self.assertEqual(first.json()["parameters"]["filters"]["room"], "К238")
        self.assertEqual(first.json()["parameters"]["data_names"], ["Meter A", "Meter B"])

    def test_saved_result_can_be_opened_in_another_session_by_its_owner(self):
        candidate = self.run_test(include_snapshot="1")["save_candidate"]
        entry = self.client.post(RESULTS, {"name": "Базовый", "snapshot": candidate["snapshot"]}, format="json").json()
        detail = f"{RESULTS}{entry['id']}/"

        new_session = APIClient()
        self.assertEqual(new_session.get(RESULTS).status_code, 401)
        self.assertEqual(new_session.post(RESULTS, {}, format="json").status_code, 401)
        self.assertEqual(new_session.get(detail).status_code, 401)
        new_session.force_authenticate(self.other_user)
        self.assertEqual(new_session.get(RESULTS).json()["count"], 0)
        self.assertEqual(new_session.get(detail).status_code, 404)
        new_session.force_authenticate(self.owner)
        self.assertEqual(new_session.get(RESULTS).json()["results"][0]["name"], "Базовый")
        self.assertEqual(new_session.get(detail).json(), entry)

    def test_modified_snapshot_or_different_owner_cannot_save(self):
        token = self.run_test(include_snapshot="1")["save_candidate"]["snapshot"]
        self.assertEqual(self.client.post(RESULTS, {"name": "Тест", "snapshot": token + "x"}, format="json").status_code, 400)
        self.client.force_authenticate(self.other_user)
        self.assertEqual(self.client.post(RESULTS, {"name": "Тест", "snapshot": token}, format="json").status_code, 400)
        self.assertFalse(SavedTestResult.objects.exists())

    def test_ordinary_z_test_keeps_previous_response(self):
        self.assertEqual(self.run_test(), STATISTICS)
