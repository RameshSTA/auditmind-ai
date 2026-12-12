"""Ingestion-specific exceptions, built on the shared RFC 7807 error hierarchy. Lives in the
application layer, not domain — the domain layer stays framework-free; ``shared.errors`` imports
FastAPI, so anything built on it belongs at or above the application layer, the same place
``identity``'s services raise ``AuthorizationError`` from."""

from __future__ import annotations

from fastapi import status

from auditmind_api.shared.errors import AuditMindError


class UnsupportedMimeTypeError(AuditMindError):
    type_slug = "unsupported-mime-type"
    title = "Unsupported document type"
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY


class DocumentParsingError(AuditMindError):
    type_slug = "document-parsing-failed"
    title = "Document could not be parsed"
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY


class ConnectorNotConfiguredError(AuditMindError):
    """An accounting connector (Xero/MYOB) was used without its OAuth2
    credentials configured. A 503, not a 500: the deployment is missing
    configuration, not the code failing — and the message names the env vars
    to set. The connector refuses cleanly; it never pretends to sync."""

    type_slug = "connector-not-configured"
    title = "Accounting connector is not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class ConnectorNotConnectedError(AuditMindError):
    """A sync was requested for a configured provider with no stored access
    token. A 409: the provider is configured, but the connect flow has not
    produced a persisted token — and token persistence is not implemented in
    this phase, so live sync is not wired. The message says so plainly."""

    type_slug = "connector-not-connected"
    title = "Accounting provider is not connected"
    status_code = status.HTTP_409_CONFLICT


class ConnectorError(AuditMindError):
    """The accounting provider's API answered with an error (or could not be
    reached) during an OAuth2 exchange or a data call. A 502: the failure is
    upstream, and the detail carries the provider's status, not a stack
    trace."""

    type_slug = "connector-error"
    title = "Accounting provider request failed"
    status_code = status.HTTP_502_BAD_GATEWAY


class OcrUnavailableError(DocumentParsingError):
    """A scanned PDF needs OCR and the OCR backend is not installed or cannot
    run in this deployment. A subclass of ``DocumentParsingError`` (same 422)
    so existing error handling treats it as a parse failure — with a message
    that names the deployment fix (install tesseract) instead of blaming the
    document."""

    type_slug = "ocr-unavailable"
    title = "OCR is not available in this deployment"


class ParserNotConfiguredError(AuditMindError):
    """A layout parser backend was selected (or is required) without the
    configuration it needs — API key, package, or credentials. A 503, not
    a 500: the deployment is missing configuration, not the code failing —
    and the message names exactly what to set. The parse refuses cleanly;
    it never pretends a vendor read the document."""

    type_slug = "parser-not-configured"
    title = "Parser backend is not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
