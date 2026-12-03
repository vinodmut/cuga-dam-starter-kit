"""Private JSONL trace of messages received by the ACP stdio connection."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
from typing import Any, TextIO
from urllib.parse import urlsplit


_REDACTED = "[REDACTED]"
_MAX_STRING_LENGTH = 8192
_MAX_COLLECTION_ITEMS = 64
_MAX_DEPTH = 16
_SENSITIVE_KEY_PARTS = (
    "authorization",
    "apikey",
    "credential",
    "cookie",
    "header",
    "password",
    "privatekey",
    "secret",
    "token",
)


def _safe_url(value: str) -> str:
    """Keep an endpoint's origin without URL credentials, paths, or queries."""
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return _REDACTED
        port = f":{parsed.port}" if parsed.port is not None else ""
        return f"{parsed.scheme}://{parsed.hostname}{port}/..."
    except ValueError:
        return _REDACTED


def _safe_value(value: Any, *, key: str = "", depth: int = 0) -> Any:
    normalized_key = re.sub(r"[^a-z0-9]", "", key.lower())
    if any(part in normalized_key for part in _SENSITIVE_KEY_PARTS) or normalized_key in {
        "data",
        "env",
    }:
        return _REDACTED
    if normalized_key in {"url", "uri"}:
        return _safe_url(value) if isinstance(value, str) else _REDACTED
    if depth >= _MAX_DEPTH:
        return "[MAX_DEPTH]"
    if isinstance(value, dict):
        items = list(value.items())
        result = {
            str(name): _safe_value(item, key=str(name), depth=depth + 1)
            for name, item in items[:_MAX_COLLECTION_ITEMS]
        }
        if len(items) > _MAX_COLLECTION_ITEMS:
            result["_omitted_keys"] = len(items) - _MAX_COLLECTION_ITEMS
        return result
    if isinstance(value, list):
        result = [_safe_value(item, depth=depth + 1) for item in value[:_MAX_COLLECTION_ITEMS]]
        if len(value) > _MAX_COLLECTION_ITEMS:
            result.append({"_omitted_items": len(value) - _MAX_COLLECTION_ITEMS})
        return result
    if isinstance(value, str):
        if len(value) > _MAX_STRING_LENGTH:
            return value[:_MAX_STRING_LENGTH] + f"...[TRUNCATED {len(value) - _MAX_STRING_LENGTH} CHARS]"
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "[UNSUPPORTED_VALUE]"


class AcpInboundLog:
    """Append sanitized incoming JSON-RPC messages without touching stdout."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            self._file: TextIO = os.fdopen(descriptor, "a", encoding="utf-8", buffering=1)
        except BaseException:
            os.close(descriptor)
            raise
        self._failed = False

    def __call__(self, event: Any) -> None:
        if getattr(getattr(event, "direction", None), "value", None) != "incoming" or self._failed:
            return
        message = event.message
        if not isinstance(message, dict):
            return
        kind = (
            "request"
            if "method" in message and "id" in message
            else ("notification" if "method" in message else "response")
        )
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "direction": "incoming",
            "kind": kind,
            "method": message.get("method"),
            "id": message.get("id"),
            "message": _safe_value(message),
        }
        try:
            self._file.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError as exc:
            self._failed = True
            logging.getLogger(__name__).warning("ACP input trace write failed (%s)", type(exc).__name__)

    def close(self) -> None:
        try:
            self._file.close()
        except OSError as exc:
            logging.getLogger(__name__).warning("ACP input trace close failed (%s)", type(exc).__name__)


def open_inbound_log() -> AcpInboundLog | None:
    """Use CUGA_FOLDER by default; allow an explicit absolute path override."""
    path_value = os.environ.get("CUGA_ACP_INBOUND_LOG")
    if path_value == "off":
        return None
    folder = os.environ.get("CUGA_FOLDER")
    if not path_value and not folder:
        return None
    path = Path(path_value) if path_value else Path(folder) / "acp-inbound.jsonl"
    if not path.is_absolute():
        logging.getLogger(__name__).warning("ACP input trace path must be absolute")
        return None
    try:
        return AcpInboundLog(path)
    except OSError as exc:
        logging.getLogger(__name__).warning("ACP input trace unavailable (%s)", type(exc).__name__)
        return None
