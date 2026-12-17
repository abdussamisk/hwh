"""Security hygiene: secret/PII redaction and webhook signature verification."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

REDACTED = "[REDACTED]"
REDACTED_EMAIL = "[REDACTED_EMAIL]"

# Ordered: key/value assignments first, then token formats, then PII.
_KV_RE = re.compile(
    r"(?i)([\"']?\b(?:password|passwd|pwd|secret|client_secret|api[_-]?key|apikey|"
    r"access[_-]?token|refresh[_-]?token|auth[_-]?token|session[_-]?token|bearer|"
    r"token|authorization)\b[\"']?\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;&}\]]+)"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{3,}")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b")
_AWS_RE = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_GH_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")
_SLACK_RE = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_URL_CRED_RE = re.compile(r"(://[^/\s:@]+:)([^/\s@]+)(@)")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|key|api_key|secret|password|access_token)=)([^&\s#]+)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)


_SECRET_KEY_RE = re.compile(
    r"(?i)^(?:password|passwd|pwd|secret|client_secret|api[_-]?key|apikey|"
    r"access[_-]?token|refresh[_-]?token|auth[_-]?token|token|authorization)$"
)
def redact_string(text: str) -> str:
    if not text:
        return text
    result = text
    # Cheap substring guards keep benign payload strings off the regex engine.
    if "PRIVATE KEY" in result:
        result = _PRIVATE_KEY_RE.sub(REDACTED, result)
    if "://" in result and "@" in result:
        result = _URL_CRED_RE.sub(rf"\1{REDACTED}\3", result)
    if (
        "key" in result
        or "token" in result
        or "secret" in result
        or "password" in result
        or "passwd" in result
        or "pwd" in result
        or "bearer" in result
        or "authorization" in result
        or "Bearer" in result
        or "Authorization" in result
        or "Password" in result
        or "Token" in result
        or "Secret" in result
        or "Key" in result
    ):
        result = _KV_RE.sub(rf"\1{REDACTED}", result)
        if "bearer" in result.lower():
            result = _BEARER_RE.sub(f"Bearer {REDACTED}", result)
    if "sk-" in result:
        result = _SK_RE.sub(REDACTED, result)
    if "AKIA" in result or "ASIA" in result:
        result = _AWS_RE.sub(REDACTED, result)
    if "_" in result and "gh" in result:
        result = _GH_RE.sub(REDACTED, result)
    if "xox" in result:
        result = _SLACK_RE.sub(REDACTED, result)
    if "eyJ" in result:
        result = _JWT_RE.sub(REDACTED, result)
    if ("?" in result or "&" in result) and "=" in result:
        result = _QUERY_SECRET_RE.sub(rf"\1{REDACTED}", result)
    if "@" in result:
        result = _EMAIL_RE.sub(REDACTED_EMAIL, result)
    return result


def redact_value(value: Any) -> Any:
    """Recursively redact secrets/PII from JSON-like payloads."""
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _SECRET_KEY_RE.match(key_str):
                redacted[key_str] = REDACTED
            else:
                redacted[key_str] = redact_value(item)
        return redacted
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    return value


def compute_hmac_signature(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_hmac_signature(body: bytes, signature_header: str | None, secret: str) -> bool:
    if not signature_header:
        return False
    provided = signature_header.strip()
    if provided.lower().startswith("sha256="):
        provided = provided[7:]
    expected = compute_hmac_signature(body, secret)
    return hmac.compare_digest(provided.lower(), expected.lower())


def verify_bearer_token(authorization: str | None, api_key: str) -> bool:
    if not authorization:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    return hmac.compare_digest(token.strip(), api_key)
