"""FastAPI dependencies wiring the Xero Sync context into the request lifecycle.

This factory builds the service *without* its Risk bridges (transaction
import, rule scan, anomaly read): this context may not import another
context, and import-linter follows the transitive path, so no module in here
may even import the composition-root module that builds them. The wired
service comes from the application factory — ``main.py`` overrides this
dependency with the composition root's ``build_xero_sync_service`` (see
``auditmind_api.composition.xero_risk_bridges``). A service built by this
factory fails closed with ``XeroBridgeNotWiredError`` (503) if a sync or a
monitoring step is attempted, instead of silently skipping it.
"""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.settings import Settings, get_settings
from auditmind_api.xero_sync.application.services import XeroSyncConfig, XeroSyncService
from auditmind_api.xero_sync.infrastructure.repository import PostgresXeroSyncRepository
from auditmind_api.xero_sync.infrastructure.token_cipher import FernetXeroTokenCipher
from auditmind_api.xero_sync.infrastructure.xero_client import (
    HttpxXeroApiClient,
    XeroClientConfig,
)


def get_xero_sync_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> XeroSyncService:
    """Builds the service. The token cipher is wired only when a Fernet key
    is configured — without one, connecting refuses cleanly (see
    ``XeroSyncService``) instead of storing a token in the clear; every
    other endpoint keeps working. Risk bridges are None here — see the module
    docstring; the application factory wires them."""
    try:
        token_cipher = (
            FernetXeroTokenCipher(settings.xero_token_encryption_key)
            if settings.xero_token_encryption_key
            else None
        )
    except Exception:
        token_cipher = None
    return XeroSyncService(
        repository=PostgresXeroSyncRepository(session),
        client=HttpxXeroApiClient(
            XeroClientConfig(
                client_id=settings.xero_client_id,
                client_secret=settings.xero_client_secret,
                redirect_uri=settings.xero_redirect_uri,
            )
        ),
        token_cipher=token_cipher,
        transaction_sink=None,
        rule_scan=None,
        anomaly_reader=None,
        audit_recorder=PostgresAuditTrailRecorder(session),
        config=XeroSyncConfig(
            client_id=settings.xero_client_id,
            client_secret=settings.xero_client_secret,
            redirect_uri=settings.xero_redirect_uri,
            webhook_key=settings.xero_webhook_key,
        ),
    )
