"""
Credential/secret redaction utilities.

This module owns the compiled regex and the public `redact_string` helper so
that any part of the codebase (logging, exception mapping, etc.) can scrub
secrets from strings without depending on the logging-configuration module.
"""

import builtins
import re
from collections.abc import Sized
from typing import Final

from litellm.constants import MINIMUM_CUSTOM_KEY_LENGTH
from litellm.rust_bridge import diagnostics

REDACTED: Final = "REDACTED"


def _build_secret_patterns() -> "re.Pattern[str]":
    patterns: Final[list[str]] = [
        # PEM private key / certificate blocks
        r"-----BEGIN[A-Z \-]*PRIVATE KEY-----[\s\S]*?-----END[A-Z \-]*PRIVATE KEY-----",
        # GCP OAuth2 access tokens (ya29.*)
        r"\bya29\.[A-Za-z0-9_.~+/-]+",
        # Credential %s formatting (space separator, no key= prefix)
        r"(?:client_secret|azure_password|azure_username)\s+[^\s,'\"})\]{}>]+",
        # AWS access key IDs
        r"(?:AKIA|ASIA)[0-9A-Z]{16}",
        # Bearer tokens (OAuth, JWT, etc.)
        r"Bearer\s+[A-Za-z0-9\-._~+/]{10,}=*",
        # Basic auth headers
        r"Basic\s+[A-Za-z0-9+/]{10,}={0,2}",
        # OpenAI / Anthropic sk- prefixed keys
        rf"sk-[A-Za-z0-9\-_]{{{MINIMUM_CUSTOM_KEY_LENGTH - len('sk-')},}}",
        # Credentials passed as URL query params. Terminated by "&" like the key=
        # and sig= patterns below, so the rest of the request line survives in an
        # access log. Must precede the generic patterns to win at the same position.
        r"(?<=[?&])(?:api[_-]?key|\w*(?:token|password|passwd|client_secret|secret_key|_secret))"
        r"=[^\s&'\"]+",
        # Generic api_key / api-key / apikey (handles 'key': 'value' dict repr)
        r"(?:api[_-]?key)['\"]?\s*[:=]\s*['\"]?[^\s,'\"})\]{}>]{8,}",
        # x-api-key / api-key header values (handles 'key': 'value' dict repr)
        r"(?:x-api-key|api-key)['\"]?\s*[:=]\s*['\"]?[^\s,'\"})\]{}>]+",
        # Anthropic internal header keys
        r"x-ak-[A-Za-z0-9\-_]{20,}",
        # Google API keys (bare key value)
        r"AIza[0-9A-Za-z\-_]{35}",
        # URL query-param key=VALUE (e.g. ?key=AIza... or &key=...) — catches the
        # full "key=<secret>" fragment so the value is redacted regardless of format.
        r"(?<=[?&])key=[^\s&'\"]{8,}",
        # Password / secret params (handles key=value and 'key': 'value')
        # Word boundary prevents O(n^2) backtracking on long word-char runs.
        r"(?:^|(?<=\W))\w*(?:password|passwd|client_secret|secret_key|_secret)"
        r"['\"]?\s*[:=]\s*['\"]?[^\s,'\"})\]{}>]+",
        # Database connection string credentials (scheme://user:pass@host).
        # The user half stops at the ":" separator and both halves are length-capped,
        # so a long attacker-supplied URL cannot backtrack quadratically.
        r"(?<=://)[^\s'\":]{0,4096}:[^\s'\"]{1,4096}(?=@)",
        # Databricks personal access tokens
        r"dapi[0-9a-f]{32}",
        # Module-level provider keys logged as litellm.<provider>_key=<value>
        r"litellm\.[A-Za-z0-9_]*_key['\"]?\s*[:=]\s*['\"]?[^\s,'\"})\]{}>]+",
        # ── Key-name-based redaction ──
        # Catches secrets inside dicts/config dumps by matching on the KEY name
        # regardless of what the value looks like.
        # e.g. 'master_key': 'any-value-here', "database_url": "postgres://..."
        # private_key with PEM-aware value capture
        r"""private_key['\"]?\s*[:=]\s*['\"]?(?:-----BEGIN[A-Z \-]*PRIVATE KEY-----[\s\S]*?-----END[A-Z \-]*PRIVATE KEY-----|[^\s,'\"})\]{}>]+)""",
        r"(?:master_key|xai_key|database_url|db_url|connection_string|"
        r"aws_secret_access_key|aws_session_token|aws_access_key_id|s3_secret_access_key|s3_access_key_id|"
        r"signing_key|encryption_key|"
        r"auth_token|access_token|refresh_token|authorization_token|"
        r"slack_webhook_url|webhook_url|"
        r"database_connection_string|"
        r"huggingface_token|jwt_secret)"
        r"""['\"]?\s*[:=]\s*['\"]?(?:(?:Bearer|Basic)\s+)?[^\s,'\"})\]{}>]+""",
        # A quoted authorization key (a Responses MCP tool's credential) unless null, a boolean, or already masked
        r"""\bauthorization['\"]\s*[:=]\s*['\"]?"""
        r"""(?!(?:null|None|true|false)(?![^\s,'\"})\]{}>])|(?:(?:Bearer|Basic)\s+)?[^\s,'\"})\]{}>]*\*{3})"""
        r"""(?:(?:Bearer|Basic)\s+)?[^\s,'\"})\]{}>]+""",
        # Raw JWTs (without Bearer prefix)
        r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*",
        # Azure SAS tokens in URLs. The delimiter is a lookbehind, like the
        # `key=` pattern above, so the `?` or `&` survives and the redacted URL
        # stays well formed (this string is often a request line in a log).
        r"(?<=[?&])sig=[A-Za-z0-9%+/=]+",
        # Full JSON service-account blobs (single-line and multi-line)
        r'\{[^{}]*"type"\s*:\s*"service_account"[^{}]*(?:\{[^{}]*\}[^{}]*)*\}',
    ]
    return re.compile("|".join(patterns), re.IGNORECASE)


_SECRET_RE: Final = _build_secret_patterns()

MAX_FULL_REDACTION_CHARS: Final = 16384
_MAX_SAFE_INT_BITS: Final = 1024


def _preview_safe_str(text: str, max_chars: int) -> str:
    if not text:
        return "''"
    if len(text) > MAX_FULL_REDACTION_CHARS:
        return f"<oversized str, redacted> [truncated, total {len(text)} chars]"
    rendered: Final = repr(redact_string(text))
    if len(rendered) <= max_chars:
        return rendered
    suffix: Final = f"... [truncated, total {len(text)} chars]"
    budget: Final = max_chars - len(suffix)
    return f"{rendered[:budget]}{suffix}" if budget > 0 else f"<str, total {len(text)} chars, redacted>"


def _builtin_container_label(value_type: type[object]) -> str | None:
    if value_type is dict:
        return "dict"
    if value_type is list:
        return "list"
    if value_type is tuple:
        return "tuple"
    if value_type is set:
        return "set"
    if value_type is frozenset:
        return "frozenset"
    return None


def _preview_safe_container_or_bytes(value: object) -> str | None:
    if type(value) is bytes:
        return f"<bytes, total {len(value)} bytes, redacted> [truncated]"
    if type(value) is bytearray:
        return f"<bytearray, total {len(value)} bytes, redacted> [truncated]"
    label: Final = _builtin_container_label(type(value))
    if label is not None and isinstance(value, Sized):
        return f"<{label}, len={len(value)}> [truncated {label}]"
    return None


def _raw_safe_error_preview(value: object, max_chars: int) -> str:
    if value is None:
        return "None"
    if type(value) is bool:
        return "True" if value else "False"
    if type(value) is int:
        return repr(value) if value.bit_length() <= _MAX_SAFE_INT_BITS else f"<int, bits={value.bit_length()}>"
    if type(value) is float:
        return repr(value)
    if type(value) is str:
        return _preview_safe_str(value, max_chars)
    container_preview: Final = _preview_safe_container_or_bytes(value)
    return container_preview if container_preview is not None else "<object>"


def format_safe_error_preview(value: object, *, max_chars: int = 2048) -> str:
    if max_chars <= 0:
        return ""
    preview: Final = _raw_safe_error_preview(value, max_chars)
    return preview if len(preview) <= max_chars else preview[:max_chars]


_MAX_BUILTIN_EXCEPTION_NAME_LEN: Final = 64


def _safe_exception_type_label(exc_type: type[BaseException]) -> str:
    if type(exc_type) is not type:
        return "Exception"
    name: Final = type.__getattribute__(exc_type, "__name__")
    if type(name) is not str or len(name) > _MAX_BUILTIN_EXCEPTION_NAME_LEN:
        return "Exception"
    return name if getattr(builtins, name, None) is exc_type else "Exception"


def _raw_exception_args(exc: BaseException) -> tuple[object, ...]:
    return BaseException.args.__get__(exc, BaseException)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]  # typeshed types BaseException.args as tuple instead of getset_descriptor


def format_safe_exception_summary(exc: BaseException, *, max_chars: int = 2048) -> str:
    if max_chars <= 0:
        return ""
    type_label: Final = _safe_exception_type_label(type(exc))
    args: Final = _raw_exception_args(exc)
    if len(args) == 1:
        prefix: Final = f"{type_label}("
        inner_budget: Final = max_chars - len(prefix) - 1
        if inner_budget > 0:
            inner: Final = format_safe_error_preview(args[0], max_chars=inner_budget)
            rendered: Final = f"{prefix}{inner})"
            return rendered if len(rendered) <= max_chars else rendered[:max_chars]
    return type_label if len(type_label) <= max_chars else type_label[:max_chars]


def python_redact_string(value: str) -> str:
    return _SECRET_RE.sub(REDACTED, value)


_python_redact_string = python_redact_string


def redact_string(value: str) -> str:
    """Scrub known secret/credential patterns from *value* and return the result."""
    return diagnostics.run(lambda native: native.redact_text(value), lambda: python_redact_string(value))


_UNIX_SYSTEM_PATH: Final = r"/(?:etc|var|opt|usr|home|root|private|Users|tmp|mnt|srv)/[^\s'\"\)\]}>,]+"
_WINDOWS_DRIVE_PATH: Final = r"[A-Za-z]:\\[^\s'\"\)\]}>,]+"
_PRIVATE_OR_LOOPBACK_IPV4: Final = (
    r"\b(?:10(?:\.\d{1,3}){3}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|192\.168(?:\.\d{1,3}){2}|127(?:\.\d{1,3}){3})\b"
)
_INTERNAL_SUFFIX_HOSTNAME: Final = r"\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:internal|local|corp|lan|intra|private)\b"
_INTERNAL_DETAIL_RE: Final = re.compile(
    "|".join((_UNIX_SYSTEM_PATH, _WINDOWS_DRIVE_PATH, _PRIVATE_OR_LOOPBACK_IPV4, _INTERNAL_SUFFIX_HOSTNAME)),
    re.IGNORECASE,
)
_TRACEBACK_MARKER: Final = "Traceback (most recent call last):"


def _python_redact_internal_details(value: str) -> str:
    """Drop an embedded traceback and scrub filesystem paths and internal hostnames,
    on top of redact_string(). For client-facing messages only: server logs keep this detail."""
    marker_index: Final = value.find(_TRACEBACK_MARKER)
    without_traceback: Final = value[:marker_index].rstrip() if marker_index != -1 else value
    return _INTERNAL_DETAIL_RE.sub(REDACTED, python_redact_string(without_traceback))


def redact_internal_details(value: str) -> str:
    return diagnostics.run(
        lambda native: native.redact_client_message(value), lambda: _python_redact_internal_details(value)
    )


def python_redact_structured_value(key: str | None, value: str) -> str:
    """Scrub *value* as it appeared under *key* inside a structured record.

    redact_string() replaces a whole ``key: value`` span with REDACTED, which is
    fine inside free text but destroys the surrounding syntax when the span is a
    JSON member rather than message content. This renders the pair the way a dict
    repr would, so the key-name patterns still fire, but collapses only the value
    so the caller's structure survives.
    """
    scrubbed: Final = python_redact_string(value)
    if scrubbed != value or key is None:
        return scrubbed
    rendered: Final = f"'{key}': '{value}'"
    return REDACTED if python_redact_string(rendered) != rendered else value


_python_redact_structured_value = python_redact_structured_value


def redact_structured_value(key: str | None, value: str) -> str:
    return diagnostics.run(
        lambda native: native.redact_structured_text(key, value),
        lambda: python_redact_structured_value(key, value),
    )
