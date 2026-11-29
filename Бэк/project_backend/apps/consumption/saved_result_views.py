from uuid import uuid4

from django.core import signing
from django.db import DatabaseError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .analytics_client import AnalyticsServiceUnavailable
from .models import SavedTestResult


SNAPSHOT_SALT = "consumption.saved_test_result"
FORMAT_VERSION = 1
PERIOD_COMPARISON = "period_comparison"


def issue_save_candidate(owner, parameters, result):
    calculated_at = timezone.now().isoformat()
    snapshot = signing.dumps({
        "owner_id": str(owner.pk),
        "run_id": str(uuid4()),
        "kind": PERIOD_COMPARISON,
        "format_version": FORMAT_VERSION,
        "calculated_at": calculated_at,
        "parameters": parameters,
        "result": result,
    }, salt=SNAPSHOT_SALT, compress=True)
    return {"snapshot": snapshot, "calculated_at": calculated_at, "parameters": parameters}


def _read_snapshot(token, owner):
    try:
        snapshot = signing.loads(token, salt=SNAPSHOT_SALT)
    except signing.BadSignature as exc:
        raise ValidationError({"detail": "Не удалось проверить результат. Выполните тест ещё раз"}) from exc
    if (snapshot.get("owner_id") != str(owner.pk)
            or snapshot.get("format_version") != FORMAT_VERSION
            or snapshot.get("kind") != PERIOD_COMPARISON):
        raise ValidationError({"detail": "Этот результат недоступен для сохранения"})
    return snapshot


class SaveResultInput(serializers.Serializer):
    name = serializers.CharField(max_length=SavedTestResult._meta.get_field("name").max_length)
    snapshot = serializers.CharField(trim_whitespace=False)


class SavedResultSummary(serializers.ModelSerializer):
    class Meta:
        model = SavedTestResult
        fields = ("id", "name", "kind", "calculated_at", "saved_at")


class SavedResultDetail(SavedResultSummary):
    class Meta(SavedResultSummary.Meta):
        fields = (*SavedResultSummary.Meta.fields, "format_version", "parameters", "result")


class SavedResultPagination(PageNumberPagination):
    page_size = 20


class PrivateResultView(APIView):
    permission_classes = (IsAuthenticated,)

    def finalize_response(self, request, response, *args, **kwargs):
        response["Cache-Control"] = "private, no-store"
        return super().finalize_response(request, response, *args, **kwargs)


class SavedResultListView(PrivateResultView):
    def get(self, request):
        paginator = SavedResultPagination()
        try:
            entries = paginator.paginate_queryset(SavedTestResult.objects.filter(owner=request.user), request)
        except DatabaseError as exc:
            raise AnalyticsServiceUnavailable("Не удалось загрузить сохранённые результаты") from exc
        return paginator.get_paginated_response(SavedResultSummary(entries, many=True).data)

    def post(self, request):
        input_data = SaveResultInput(data=request.data)
        if not input_data.is_valid():
            raise ValidationError({"detail": "Укажите имя до 120 символов и результат выполненного теста"})
        data = input_data.validated_data
        snapshot = _read_snapshot(data["snapshot"], request.user)
        try:
            entry, created = SavedTestResult.objects.get_or_create(
                owner=request.user, run_id=snapshot["run_id"], name=data["name"],
                defaults={
                    "kind": snapshot["kind"],
                    "format_version": snapshot["format_version"],
                    "calculated_at": parse_datetime(snapshot["calculated_at"]),
                    "parameters": snapshot["parameters"],
                    "result": snapshot["result"],
                },
            )
        except DatabaseError as exc:
            raise AnalyticsServiceUnavailable("Не удалось сохранить результат теста") from exc
        return Response(SavedResultDetail(entry).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class SavedResultDetailView(PrivateResultView):
    def get(self, request, result_id):
        try:
            entry = SavedTestResult.objects.filter(owner=request.user, pk=result_id).first()
        except DatabaseError as exc:
            raise AnalyticsServiceUnavailable("Не удалось открыть сохранённый результат") from exc
        if entry is None:
            raise NotFound("Сохранённый результат не найден")
        return Response(SavedResultDetail(entry).data)
