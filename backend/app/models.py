"""API request/response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


EventType = Literal[
    "deploy",
    "build",
    "config_change",
    "infra_change",
    "error_log",
    "metric",
    "health_check",
]
Severity = Literal["info", "warning", "error", "critical"]
ServiceTier = Literal["critical", "high", "standard"]
DependencyType = Literal["sync_api", "async_queue", "db", "config"]
IncidentStatus = Literal["open", "investigating", "mitigated", "resolved"]


class EventIn(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    event_id: str | None = Field(default=None, max_length=200)
    source: str = Field(default="api", max_length=100)
    service: str = Field(validation_alias=AliasChoices("service", "service_id", "service_name"))
    event_type: EventType
    environment: str = Field(default="production", max_length=100)
    severity: Severity = "info"
    occurred_at: datetime | None = Field(
        default=None,
        validation_alias=AliasChoices("occurred_at", "timestamp", "ts"),
    )
    fingerprint: str | None = Field(default=None, max_length=128)
    payload: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("payload", "data"),
    )

    @field_validator("service", "environment", "source")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("must not be blank")
        return cleaned

    @field_validator("event_id")
    @classmethod
    def _clean_event_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("payload", mode="before")
    @classmethod
    def _payload_dict(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("payload must be an object")
        return value


class ServiceIn(BaseModel):
    id: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    tier: ServiceTier = "standard"
    owner: str = Field(default="", max_length=200)
    repo_url: str = Field(default="", max_length=500)

    @field_validator("name")
    @classmethod
    def _name_strip(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned


class DependencyIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    upstream_service_id: str = Field(
        validation_alias=AliasChoices("upstream_service_id", "upstream_service", "upstream")
    )
    downstream_service_id: str = Field(
        validation_alias=AliasChoices("downstream_service_id", "downstream_service", "downstream")
    )
    dependency_type: DependencyType = "sync_api"
    criticality: int = Field(default=3, ge=1, le=5)


class RiskEvaluateIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    service: str | None = Field(
        default=None,
        validation_alias=AliasChoices("service", "service_name"),
    )
    service_id: str | None = Field(default=None)
    change_type: str = Field(min_length=1)
    changed_components: list[str] = Field(default_factory=list, max_length=100)
    environment: str = "production"

    @field_validator("changed_components", mode="before")
    @classmethod
    def _components_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [str(item) for item in value]
        raise ValueError("changed_components must be a list of strings")


class FeedbackIn(BaseModel):
    confirmed_change_id: str | None = None
    status: IncidentStatus | None = None
    notes: str | None = Field(default=None, max_length=1000)


class MemoryReflectIn(BaseModel):
    query: str = Field(min_length=3, max_length=1000)
    service: str | None = Field(default=None, max_length=200)
    environment: str | None = Field(default=None, max_length=100)
    budget: Literal["low", "mid", "high"] | None = None

    @field_validator("query")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("query must be at least 3 characters")
        return cleaned

    @field_validator("service", "environment")
    @classmethod
    def _clean_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class InvestigationOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    root_cause_hypothesis: str = Field(min_length=1, max_length=4000)
    suspected_change_ids: list[str] = Field(default_factory=list, max_length=50)
    confidence: float = Field(ge=0.0, le=1.0)
    causal_chain: list[str] = Field(default_factory=list, max_length=30)
    immediate_mitigation: str = Field(min_length=1, max_length=2000)
    preventive_actions: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("suspected_change_ids", "causal_chain", "preventive_actions", mode="before")
    @classmethod
    def _coerce_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [str(item) for item in value]
        raise ValueError("must be a list of strings")
