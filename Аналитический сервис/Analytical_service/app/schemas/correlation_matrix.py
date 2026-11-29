from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator


CorrelationMethod = Literal["pearson", "spearman"]
CorrelationMetric = Literal["energy_kwh", "available_energy_kwh", "active_power_w_avg"]
UndefinedCorrelation = Literal["insufficient_overlap", "constant_series"]


class CorrelationCell(BaseModel):
    coefficient: float | None
    observations: int
    reason: UndefinedCorrelation | None = None


def month_bounds(month: str) -> tuple[datetime, datetime]:
    year, number = map(int, month.split("-"))
    moscow = ZoneInfo("Europe/Moscow")
    return (
        datetime(year, number, 1, tzinfo=moscow),
        datetime(year + (number == 12), number % 12 + 1, 1, tzinfo=moscow),
    )


class CorrelationMatrixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    method: CorrelationMethod
    metric: CorrelationMetric | Literal["auto"] = "energy_kwh"
    data_names: list[str] = Field(min_length=2, max_length=20)

    @field_validator("month")
    @classmethod
    def validate_month(cls, month: str) -> str:
        month_bounds(month)
        return month

    @field_validator("data_names")
    @classmethod
    def validate_names(cls, names: list[str]) -> list[str]:
        if any(not name.strip() for name in names) or len(names) != len(set(names)):
            raise ValueError("Укажите разные счётчики с непустыми именами")
        return names


class CorrelationMatrixResponse(BaseModel):
    month: str
    method: CorrelationMethod
    start_at: datetime
    end_at: datetime
    metric: CorrelationMetric = "energy_kwh"
    unit: Literal["kWh", "kW"] = "kWh"
    data_names: list[str]
    cells: list[list[CorrelationCell]]
