from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APIClient

from apps.aggregation.client import AdapterUnavailable
from .tests import DummyUser


class CompletenessViewTests(SimpleTestCase):
    url = '/api/consumption/dashboard/device-completeness/'

    def setUp(self):
        self.client = APIClient()

    def login(self):
        user = DummyUser()
        user.is_staff = False
        self.client.force_authenticate(user=user)

    def test_requires_authentication(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)

    @patch('apps.consumption.completeness_views.request_adapter')
    def test_authenticated_user_only_gets_read_only_calendar(self, reader):
        self.login()
        reader.return_value = ({'state':'pending','year':2024}, 200)
        self.assertEqual(self.client.get(self.url, {'year':2024}).status_code, 200)
        reader.assert_called_once_with('GET', 'device-completeness?year=2024&refresh=0')
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)
        self.assertEqual(self.client.get('/api/aggregation/jobs/').status_code, 403)

    @patch('apps.consumption.completeness_views.request_adapter')
    def test_rejects_unsafe_duplicate_unknown_and_future_parameters(self, reader):
        self.login()
        for params in ({'year':1}, {'year':9999}, {'year':'2024.5'}, {'year':''},
                       {'year':[2024,2023]}, {'refresh':'yes'}, {'connection':'source'},
                       {'data_name':'meter'}, {'sql':'anything'}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.url, params).status_code, 400)
        reader.assert_not_called()

    @patch('apps.consumption.completeness_views.request_adapter')
    def test_passes_partial_and_service_errors_without_inventing_zeros(self, reader):
        self.login()
        for state in ('pending','partial','ready','busy','error'):
            reader.return_value = ({'state':state,'days':[]}, 200)
            self.assertEqual(self.client.get(self.url, {'year':2024}).json()['state'], state)
        reader.side_effect = AdapterUnavailable()
        self.assertEqual(self.client.get(self.url).status_code, 503)
