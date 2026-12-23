"""The base of every error the phone API sends as its JSON error envelope."""

from __future__ import annotations

from typing import Any


class StructuredError(RuntimeError):
    default_status = 400

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        recoverable: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = int(self.default_status if status is None else status)
        self.recoverable = bool(recoverable)
        self.details = dict(details or {})

    def to_envelope(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": str(self),
                "recoverable": self.recoverable,
                "details": self.details,
            }
        }
