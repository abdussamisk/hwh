"""Shared time, JSON, fingerprint and identifier helpers."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_utc_iso(dt: datetime) -> str:
    """Normalize any datetime to a lexicographically sortable UTC ISO string."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return (
        f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T"
        f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}.{dt.microsecond:06d}Z"
    )


def now_iso() -> str:
    return to_utc_iso(utc_now())


def parse_ts(value: Any) -> datetime:
    """Parse an ISO-8601 timestamp (or datetime) into an aware UTC datetime."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    else:
        raise ValueError("timestamp must be an ISO-8601 string")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_shift(base_iso: str, seconds: float) -> str:
    dt = parse_ts(base_iso)
    from datetime import timedelta

    return to_utc_iso(dt + timedelta(seconds=seconds))


def iso_diff_seconds(later_iso: str, earlier_iso: str) -> float:
    return (parse_ts(later_iso) - parse_ts(earlier_iso)).total_seconds()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def json_loads(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip().lower()).strip("-")
    return slug or "service"


_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_HEX_RE = re.compile(r"\b[0-9a-fA-F]{12,}\b")
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b")


_WS_RE = re.compile(r"\s+")


@lru_cache(maxsize=8192)
def _normalize_message_cached(message: str) -> str:
    text = message.strip().lower()
    text = _UUID_RE.sub("<uuid>", text)
    text = _IP_RE.sub("<ip>", text)
    text = _HEX_RE.sub("<hex>", text)
    text = _NUM_RE.sub("<n>", text)
    text = _WS_RE.sub(" ", text)
    return text[:300]


def normalize_message(message: str) -> str:
    """Create a stable error-message template for fingerprinting."""
    return _normalize_message_cached(message or "")


def message_from_payload(payload: dict[str, Any]) -> str:
    for key in ("message", "error", "msg", "log", "reason", "detail"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def compute_fingerprint(event_type: str, payload: dict[str, Any]) -> str:
    """Deterministic event/incident fingerprint based on normalized event content."""
    explicit = payload.get("fingerprint") if isinstance(payload, dict) else None
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()[:128]

    payload = payload if isinstance(payload, dict) else {}

    if event_type == "error_log":
        message = message_from_payload(payload)
        template = normalize_message(message) if message else "error_log"
        basis = f"error_log|{template}"
    elif event_type == "metric":
        name = str(
            payload.get("metric_name")
            or payload.get("metric")
            or payload.get("name")
            or "metric"
        ).strip().lower()
        basis = f"metric|{name}"
    elif event_type == "health_check":
        check = str(payload.get("check") or payload.get("name") or "health").strip().lower()
        basis = f"health_check|{check}"
    elif event_type == "build":
        stage = str(
            payload.get("stage")
            or payload.get("component")
            or payload.get("job")
            or "build"
        ).strip().lower()
        basis = f"build|{stage}"
    else:
        component = str(
            payload.get("component")
            or payload.get("service_component")
            or ""
        ).strip().lower()
        basis = f"{event_type}|{component}"

    return sha256_hex(basis)[:16]


def compact_text(value: Any, limit: int = 300) -> str:
    text = value if isinstance(value, str) else json_dumps(value)
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text
