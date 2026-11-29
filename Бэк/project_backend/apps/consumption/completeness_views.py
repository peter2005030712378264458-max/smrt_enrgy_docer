"""Authenticated read-only calendar, isolated from adapter management."""
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.aggregation.client import request_adapter


def moscow_year():
    return datetime.now(ZoneInfo('Europe/Moscow')).year


class CompletenessParameters(serializers.Serializer):
    year = serializers.IntegerField(min_value=2, default=moscow_year)
    refresh = serializers.ChoiceField(choices=('0', '1'), default='0')

    def validate_year(self, value):
        if value > moscow_year():
            raise serializers.ValidationError('Выберите завершённый или текущий год')
        return value


class DeviceCompletenessView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        if (set(request.query_params) - {'year', 'refresh'}
                or any(len(values) != 1 for _, values in request.query_params.lists())):
            raise serializers.ValidationError('Недопустимые параметры календаря')
        if 'year' in request.query_params:
            raw = request.query_params['year']
            if not raw.isascii() or not raw.isdigit() or len(raw) > 4:
                raise serializers.ValidationError('Некорректный год')
        parameters = CompletenessParameters(data=request.query_params)
        parameters.is_valid(raise_exception=True)
        result, status = request_adapter('GET', 'device-completeness?' + urlencode(parameters.validated_data))
        return Response(result, status=status)
