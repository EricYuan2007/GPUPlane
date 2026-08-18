"""Error model shared by REST / WS / CLI."""

from __future__ import annotations

from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class GpuCtlError(Exception):
    """Base application error; carries an API error code."""

    code = "internal_error"
    http_status = 500

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details

    def to_envelope(self) -> ErrorEnvelope:
        return ErrorEnvelope(error=ErrorBody(code=self.code, message=self.message, details=self.details))


class NotFoundError(GpuCtlError):
    code = "not_found"
    http_status = 404


class ConflictError(GpuCtlError):
    code = "conflict"
    http_status = 409


class ValidationError(GpuCtlError):
    code = "validation_error"
    http_status = 422


class UnauthorizedError(GpuCtlError):
    code = "unauthorized"
    http_status = 401


class ForbiddenError(GpuCtlError):
    code = "forbidden"
    http_status = 403


class UnavailableError(GpuCtlError):
    code = "unavailable"
    http_status = 503
