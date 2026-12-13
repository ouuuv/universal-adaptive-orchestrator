"""Error taxonomy for UAO.

The taxonomy mirrors the integration specification (UAO-DOC-04 section 8):
every connector failure is classified so the orchestrator can decide whether a
retry is safe, whether a human must intervene, or whether the result is simply
a valid negative outcome.
"""

from __future__ import annotations

from enum import Enum


class ErrorCategory(str, Enum):
    AUTHENTICATION = "AUTHENTICATION"
    AUTHORIZATION = "AUTHORIZATION"
    INVALID_INPUT = "INVALID_INPUT"
    UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    TRANSIENT_UNAVAILABLE = "TRANSIENT_UNAVAILABLE"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"
    CANCELED = "CANCELED"
    OUTPUT_INVALID = "OUTPUT_INVALID"
    SECURITY_BLOCK = "SECURITY_BLOCK"
    UNKNOWN = "UNKNOWN"


RETRYABLE_CATEGORIES = {
    ErrorCategory.RATE_LIMITED,
    ErrorCategory.TIMEOUT,
    ErrorCategory.TRANSIENT_UNAVAILABLE,
}


class UAOError(Exception):
    """Base class for all UAO errors."""

    category: ErrorCategory = ErrorCategory.UNKNOWN
    retryable: bool = False

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def to_dict(self) -> dict:
        return {
            "code": type(self).__name__,
            "category": self.category.value,
            "retryable": self.retryable,
            "safe_message": self.message,
            "detail": self.detail,
        }


class NotFoundError(UAOError):
    category = ErrorCategory.INVALID_INPUT


class ValidationError(UAOError):
    category = ErrorCategory.INVALID_INPUT


class InvalidTransition(UAOError):
    category = ErrorCategory.INVALID_INPUT


class PolicyDenied(UAOError):
    category = ErrorCategory.AUTHORIZATION


class SecurityBlock(UAOError):
    category = ErrorCategory.SECURITY_BLOCK


class ApprovalRequired(UAOError):
    category = ErrorCategory.AUTHORIZATION

    def __init__(self, message: str, *, approval_id: str | None = None) -> None:
        super().__init__(message, detail={"approval_id": approval_id})
        self.approval_id = approval_id


class CapabilityNotActive(UAOError):
    category = ErrorCategory.PERMANENT_FAILURE


class ConnectorError(UAOError):
    """Raised by a connector when an invocation fails."""

    def __init__(
        self,
        message: str,
        *,
        category: ErrorCategory = ErrorCategory.PERMANENT_FAILURE,
        retryable: bool | None = None,
        detail: dict | None = None,
    ) -> None:
        super().__init__(message, detail=detail)
        self.category = category
        self.retryable = category in RETRYABLE_CATEGORIES if retryable is None else retryable


class OutputInvalid(ConnectorError):
    category = ErrorCategory.OUTPUT_INVALID

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message, category=ErrorCategory.OUTPUT_INVALID, retryable=False, detail=detail)


class TimeoutError_(ConnectorError):
    category = ErrorCategory.TIMEOUT

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message, category=ErrorCategory.TIMEOUT, retryable=True, detail=detail)
