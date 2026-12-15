import re
from collections import Counter
from datetime import date

from django.db import DatabaseError
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .analytics_client import AnalyticsServiceBadGateway, AnalyticsServiceUnavailable, request_correlation_matrix
from . import published
from .dashboard_db import dashboard_connection
from .dashboard_queries import _metadata_db_alias


METRIC_UNITS = {"energy_kwh": "kWh", "available_energy_kwh": "kWh", "active_power_w_avg": "kW"}


def _electrical_meters():
    try:
        with dashboard_connection(_metadata_db_alias()) as connection:
            if published.enabled():
                return connection.execute(f"""WITH {published.metadata()} selected AS (
                    SELECT sensor_id AS id, data_name FROM sensor_metadata
                ) SELECT * FROM selected ORDER BY data_name,id""").fetchall()
            return connection.execute("""
                SELECT sd.id::text AS id, sd.sensor_name::text AS data_name
                FROM public.sensor_directory sd
                JOIN public.device_list dl ON dl.id = sd.device_listid
                JOIN public.device_type dt ON dt.id = dl.device_typeid
                WHERE replace(lower(dt.type), 'ё', 'е') = 'электросчетчик'
                  AND btrim(sd.sensor_name::text) <> ''
                ORDER BY sd.sensor_name, sd.id
            """).fetchall()
    except DatabaseError as exc:
        raise AnalyticsServiceUnavailable("Не удалось прочитать справочник электросчётчиков") from exc


def _meter_item(row):
    return {"id": row["id"], "label": row["data_name"]}


def _validate_request(data):
    required = {"month", "method", "meter_ids"}
    if not isinstance(data, dict) or not required <= set(data) <= required | {"metric"}:
        raise ValidationError({"detail": "Укажите месяц, метод корреляции и счётчики"})

    month = data["month"]
    if not isinstance(month, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ValidationError({"detail": "Выберите календарный месяц в формате ГГГГ-ММ"})
    year, number = map(int, month.split("-"))
    try:
        date(year, number, 1)
        date(year + (number == 12), number % 12 + 1, 1)
    except ValueError as exc:
        raise ValidationError({"detail": "Выберите допустимый календарный месяц"}) from exc

    method = data["method"]
    if method not in ("pearson", "spearman"):
        raise ValidationError({"detail": "Выберите метод Пирсона или Спирмена"})
    metric = data.get("metric", "energy_kwh")
    if metric not in ("auto", *METRIC_UNITS):
        raise ValidationError({"detail": "Выберите показатель для матрицы"})

    meters = data["meter_ids"]
    if (not isinstance(meters, list) or not 2 <= len(meters) <= 20
            or any(not isinstance(meter, str) or not meter.strip() for meter in meters)
            or len(set(meters)) != len(meters)):
        raise ValidationError({"detail": "Выберите от 2 до 20 разных электросчётчиков"})
    return month, method, meters, metric


class CorrelationMetersView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        return Response({"meters": [_meter_item(row) for row in _electrical_meters()]})


class CorrelationMatrixView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request):
        month, method, meter_ids, metric = _validate_request(request.data)
        rows = _electrical_meters()
        by_id = {row["id"]: row for row in rows}
        name_counts = Counter(row["data_name"] for row in rows)
        if any(meter_id not in by_id for meter_id in meter_ids):
            raise ValidationError({"detail": "Один из выбранных электросчётчиков отсутствует в справочнике"})
        selected = [by_id[meter_id] for meter_id in meter_ids]
        names = [row["data_name"] for row in selected]
        if any(name_counts[name] != 1 for name in names):
            raise ValidationError({"detail": "В справочнике есть несколько электросчётчиков с таким именем"})

        payload = {"month": month, "method": method, "data_names": names}
        if "metric" in request.data:
            payload["metric"] = metric
        result = request_correlation_matrix(payload)
        if result.get("month") != month or result.get("method") != method or result.get("data_names") != names:
            raise AnalyticsServiceBadGateway("Ответ аналитики не соответствует выбранным счётчикам и месяцу")
        if not {"start_at", "end_at", "metric", "unit", "cells"} <= result.keys():
            raise AnalyticsServiceBadGateway()
        actual_metric = result["metric"]
        if (not isinstance(actual_metric, str) or actual_metric not in METRIC_UNITS
                or result["unit"] != METRIC_UNITS[actual_metric]
                or (metric != "auto" and metric != actual_metric)):
            raise AnalyticsServiceBadGateway("Ответ аналитики не соответствует выбранному показателю")

        return Response({
            "month": month, "method": method, "start_at": result["start_at"], "end_at": result["end_at"],
            "metric": actual_metric, "requested_metric": metric, "unit": result["unit"], "cells": result["cells"],
            "meters": [_meter_item(row) for row in selected],
        })
