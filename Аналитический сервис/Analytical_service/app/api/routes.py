from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.config import get_settings
from app.core.security import verify_internal_token
from app.schemas.correlation_matrix import CorrelationMatrixRequest, CorrelationMatrixResponse
from app.schemas.period_comparison import PeriodComparisonRequest, PeriodComparisonResponse
from app.services.correlation_matrix import read_correlation_matrix
from app.services.period_comparison import compare_periods


router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok", "service": get_settings().service_name}


@router.post(
    "/internal/analytics/period-comparison",
    response_model=PeriodComparisonResponse,
    dependencies=[Depends(verify_internal_token)],
)
def period_comparison(payload: PeriodComparisonRequest):
    return compare_periods(payload)


@router.post(
    "/internal/analytics/correlation-matrix",
    response_model=CorrelationMatrixResponse,
    dependencies=[Depends(verify_internal_token)],
)
def correlation_matrix(payload: CorrelationMatrixRequest):
    return read_correlation_matrix(payload)
