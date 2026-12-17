"""Deterministic anomaly detection: static rules + EWMA/Z-score baselines.

The core `apply_detection` function is pure/in-memory so a whole event
micro-batch can be evaluated inside one SQLite WAL transaction.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .utils import compact_text, message_from_payload, normalize_message

_CRASH_LOOP_RE = re.compile(
    r"(?i)\b(oomkilled|out of memory|crashloop|crash[\s-]?loop|back[\s-]?off restarting|"
    r"segfault|panic:|fatal error|container exited|restarting failed)\b"
)


@dataclass
class DetectionResult:
    is_anomaly: bool
    z_score: float = 0.0
    rules: list[str] = field(default_factory=list)
    metric_name: str | None = None
    metric_value: float | None = None
    baseline: dict[str, Any] | None = None
    title: str = ""
    detail: dict[str, Any] = field(default_factory=dict)


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None
        return float(value)
    if isinstance(value, str):
        try:
            parsed = float(value.strip())
            if math.isnan(parsed) or math.isinf(parsed):
                return None
            return parsed
        except ValueError:
            return None
    return None


def is_health_failure(severity: str, payload: dict[str, Any]) -> bool:
    if isinstance(payload.get("healthy"), bool):
        healthy = payload["healthy"]
    elif isinstance(payload.get("ok"), bool):
        healthy = payload["ok"]
    elif "status" in payload:
        status = str(payload.get("status", "")).strip().lower()
        healthy = status not in {
            "down",
            "unhealthy",
            "fail",
            "failed",
            "error",
            "unavailable",
            "critical",
        }
    else:
        healthy = severity not in ("error", "critical")
    if severity == "critical":
        return True
    return not healthy


def metric_descriptor(
    event_type: str, severity: str, payload: dict[str, Any]
) -> tuple[str | None, float | None]:
    """Return (baseline metric_name, sample value) for an event."""
    if event_type == "metric":
        name = str(
            payload.get("metric_name") or payload.get("metric") or payload.get("name") or "metric"
        ).strip().lower()[:100]
        return name, _numeric(payload.get("value"))
    if event_type == "error_log":
        count = payload.get("count", payload.get("error_count", 1))
        value = _numeric(count)
        return "error_log_count", (value if value is not None else 1.0)
    if event_type == "health_check":
        failed = is_health_failure(severity, payload)
        return "health_check_failure", (1.0 if failed else 0.0)
    if event_type == "build":
        failed = severity in ("error", "critical") or str(payload.get("status", "")).lower() == "failed"
        if failed:
            return "build_failure", 1.0
        return None, None
    return None, None


def _derive_title(
    event_type: str,
    payload: dict[str, Any],
    rules: list[str],
    metric_name: str | None,
    service_name: str,
) -> str:
    message = message_from_payload(payload)
    if event_type == "build":
        return f"Build failure on {service_name}"
    if event_type == "health_check":
        return f"Health check failure on {service_name}"
    if event_type == "metric" and metric_name:
        return f"{metric_name} anomaly on {service_name}"
    if event_type == "error_log":
        if message:
            return f"{service_name}: {compact_text(normalize_message(message), 90)}"
        return f"Error log anomaly on {service_name}"
    if rules:
        return f"{rules[0].replace('_', ' ')} on {service_name}"
    return f"Anomaly on {service_name}"


def apply_detection(
    *,
    service_id: str,
    service_name: str,
    event_type: str,
    severity: str,
    payload: dict[str, Any],
    baseline_row: dict[str, Any] | None,
    alpha: float = 0.3,
    min_samples: int = 5,
    z_threshold: float = 3.0,
) -> tuple[DetectionResult, dict[str, Any] | None]:
    """Evaluate one event and return (detection, updated baseline row or None)."""
    metric_name, value = metric_descriptor(event_type, severity, payload)

    baseline_update: dict[str, Any] | None = None
    stat_z = 0.0
    if metric_name is not None and value is not None:
        if baseline_row is None or int(baseline_row.get("sample_count") or 0) == 0:
            baseline_update = {
                "service_id": service_id,
                "metric_name": metric_name,
                "ewma_mean": value,
                "ewma_std": 1.0,
                "sample_count": 1,
                "z_score": 0.0,
            }
        else:
            count = int(baseline_row["sample_count"])
            mean = float(baseline_row["ewma_mean"])
            std = float(baseline_row["ewma_std"])
            floor = max(0.5, 0.05 * abs(mean))
            if count >= min_samples:
                stat_z = (value - mean) / max(std, floor)
            new_mean = alpha * value + (1 - alpha) * mean
            variance = (1 - alpha) * (std ** 2) + alpha * ((value - new_mean) ** 2)
            new_std = max(math.sqrt(max(variance, 0.0)), 1e-6)
            baseline_update = {
                "service_id": service_id,
                "metric_name": metric_name,
                "ewma_mean": new_mean,
                "ewma_std": new_std,
                "sample_count": count + 1,
                "z_score": stat_z,
            }

    rules: list[str] = []
    z_floors: list[float] = []

    if event_type == "build":
        failed = severity in ("error", "critical") or str(payload.get("status", "")).lower() == "failed"
        if failed:
            rules.append("build_failure")
            z_floors.append(4.0)

    if event_type == "health_check" and is_health_failure(severity, payload):
        rules.append("health_check_failure")
        z_floors.append(4.0)

    if event_type == "error_log":
        message = message_from_payload(payload)
        count = _numeric(payload.get("count", payload.get("error_count", 1))) or 1.0
        restart_count = _numeric(payload.get("restart_count")) or 0.0
        if _CRASH_LOOP_RE.search(message) or restart_count >= 3:
            rules.append("crash_loop")
            z_floors.append(4.0)
        if count >= 10:
            rules.append("error_spike")
            z_floors.append(4.0)

    if event_type in ("metric", "error_log", "health_check"):
        if severity == "critical":
            rules.append("critical_severity")
            z_floors.append(4.0)

    if event_type == "metric" and value is not None:
        threshold = _numeric(payload.get("threshold"))
        if threshold is not None and value > threshold:
            rules.append("metric_threshold")
            z_floors.append(3.0)

    stat_anomaly = stat_z >= z_threshold
    if stat_anomaly:
        rules.append("zscore_anomaly")
        z_floors.append(float(stat_z))

    z_effective = max([3.0 if z_floors else 0.0, stat_z if stat_anomaly else 0.0, *z_floors])
    is_anomaly = bool(z_floors) or stat_anomaly

    title = ""
    if is_anomaly:
        title = _derive_title(event_type, payload, rules, metric_name, service_name)

    detection = DetectionResult(
        is_anomaly=is_anomaly,
        z_score=float(z_effective if is_anomaly else max(stat_z, 0.0)),
        rules=rules,
        metric_name=metric_name,
        metric_value=value,
        baseline=baseline_update,
        title=title,
        detail={"stat_z": stat_z},
    )
    return detection, baseline_update
