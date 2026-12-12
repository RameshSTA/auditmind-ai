"""FastAPI dependencies wiring the Accounting Sync context into the request
lifecycle.

This factory builds the service *without* its Risk bridges (transaction
import, rule scan, anomaly read): this context may not import another
context, and import-linter follows the transitive path, so no module in here
may even import the composition-root module that builds them. The wired
service comes from the application factory — ``main.py`` overrides this
dependency with the composition root's ``build_accounting_sync_service``
(see ``auditmind_api.composition.accounting_risk_bridges``). A service built
by this factory fails closed with ``AccountingBridgeNotWiredError`` (503) if
a sync or a monitoring step is attempted, instead of silently skipping it.
"""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.accounting_sync.application.services import (
    AccountingSyncService,
    ProviderConfig,
)
from auditmind_api.accounting_sync.domain.entities import Provider
from auditmind_api.accounting_sync.infrastructure.myob_client import (
    HttpxMyobApiClient,
    MyobClientConfig,
)
from auditmind_api.accounting_sync.infrastructure.quickbooks_client import (
    HttpxQuickBooksApiClient,
    QuickBooksClientConfig,
)
from auditmind_api.accounting_sync.infrastructure.repository import (
    PostgresAccountingSyncRepository,
)
from auditmind_api.accounting_sync.infrastructure.token_cipher import (
    FernetAccountingTokenCipher,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.settings import Settings, get_settings


def _cipher_for(settings: Settings, provider: Provider) -> FernetAccountingTokenCipher | None:
    key = (
        settings.quickbooks_token_encryption_key
        if provider is Provider.QUICKBOOKS
        else settings.myob_token_encryption_key
    )
    if not key:
        return None
    try:
        return FernetAccountingTokenCipher(key, provider=provider)
    except Exception:
        return None


def get_accounting_sync_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AccountingSyncService:
    """Builds the service. A token cipher is wired per provider only when
    its Fernet key is configured — without one, connecting refuses cleanly
    instead of storing a token in the clear; every other endpoint keeps
    working. Risk bridges are None here — see the module docstring; the
    application factory wires them."""
    return AccountingSyncService(
        repository=PostgresAccountingSyncRepository(session),
        clients={
            Provider.QUICKBOOKS: HttpxQuickBooksApiClient(
                QuickBooksClientConfig(
                    client_id=settings.quickbooks_client_id,
                    client_secret=settings.quickbooks_client_secret,
                    redirect_uri=settings.quickbooks_redirect_uri,
                    use_sandbox=settings.quickbooks_use_sandbox,
                )
            ),
            Provider.MYOB: HttpxMyobApiClient(
                MyobClientConfig(
                    client_id=settings.myob_client_id,
                    client_secret=settings.myob_client_secret,
                    redirect_uri=settings.myob_redirect_uri,
                )
            ),
        },
        token_ciphers={provider: _cipher_for(settings, provider) for provider in Provider},
        transaction_sink=None,
        rule_scan=None,
        anomaly_reader=None,
        audit_recorder=PostgresAuditTrailRecorder(session),
        configs={
            Provider.QUICKBOOKS: ProviderConfig(
                client_id=settings.quickbooks_client_id,
                client_secret=settings.quickbooks_client_secret,
                redirect_uri=settings.quickbooks_redirect_uri,
                use_sandbox=settings.quickbooks_use_sandbox,
            ),
            Provider.MYOB: ProviderConfig(
                client_id=settings.myob_client_id,
                client_secret=settings.myob_client_secret,
                redirect_uri=settings.myob_redirect_uri,
            ),
        },
    )
