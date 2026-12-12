"""Composition root — wiring that spans bounded contexts.

This package sits *outside* every bounded context (and outside the
import-linter containers, exactly like ``auditmind_api.main``): it is the one
place allowed to know about two contexts at once, so it can adapt one
context's public service to another context's port. No bounded context
imports this package's internals back, and nothing in here contains business
logic of its own — only adapters and factories.

Why the Accounting Risk bridges live here and nowhere else:
``accounting_sync`` needs the rule engine (run the scan over newly synced
transactions) and Risk's DQ-checked import, but the import-linter contract
puts all contexts in one layer — no context may import another. The
ports-only rule every context follows says a context that needs another
context's data defines its own minimal port; these adapters are the
implementations of those ports, built where cross-context knowledge is
allowed to live: the composition root.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.accounting_sync.application.services import (
    AccountingSyncService,
    ProviderConfig,
)
from auditmind_api.accounting_sync.domain.entities import Provider
from auditmind_api.accounting_sync.domain.ports import NewAnomaly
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
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.interface.dependencies import get_risk_service
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.settings import Settings

_ANOMALY_COLUMNS = (
    "a.id AS id, a.anomaly_type AS anomaly_type, a.severity AS severity, "
    "a.status AS status, a.transaction_id AS transaction_id, "
    "a.detected_at AS detected_at, a.details AS details, "
    "t.transaction_date AS transaction_date"
)

#: raw_payload key holding the provider record id, per provider — the dedupe
#: anchor the sink reads back from ``risk.transactions``.
_PROVIDER_ID_KEYS: dict[Provider, str] = {
    Provider.QUICKBOOKS: "quickbooks_id",
    Provider.MYOB: "myob_uid",
}


def _row_to_new_anomaly(row: Any) -> NewAnomaly:
    detected_at = row.detected_at
    if isinstance(detected_at, datetime) and detected_at.tzinfo is None:
        detected_at = detected_at.replace(tzinfo=UTC)
    return NewAnomaly(
        id=str(row.id),
        anomaly_type=str(row.anomaly_type),
        severity=str(row.severity),
        status=str(row.status),
        transaction_id=str(row.transaction_id) if row.transaction_id else None,
        transaction_date=row.transaction_date,
        detected_at=detected_at,
        details=dict(row.details) if isinstance(row.details, dict) else {},
    )


class RiskServiceTransactionSink:
    """``TransactionSink`` via ``RiskService`` (DQ-checked import).

    Dedupe reads ``risk.transactions.raw_payload`` for the provider ids this
    sync wrote there; the import itself goes through
    ``RiskService.import_transactions``, so the DQ report and audit record
    that import produces are Risk's own, not a re-implementation here.
    """

    def __init__(self, *, session: AsyncSession, risk_service: RiskService) -> None:
        self._session = session
        self._risk_service = risk_service

    async def existing_provider_ids(
        self, *, engagement_id: str, provider: Provider, provider_ids: list[str]
    ) -> set[str]:
        if not provider_ids:
            return set()
        key = _PROVIDER_ID_KEYS[provider]
        result = await self._session.execute(
            text(
                f"SELECT raw_payload->>'{key}' AS provider_id "  # noqa: S608
                "FROM risk.transactions "
                "WHERE engagement_id = :engagement_id AND source_system = :source_system"
            ),
            {
                "engagement_id": UUID(engagement_id),
                "source_system": provider.value,
            },
        )
        found = {str(row.provider_id) for row in result.all() if row.provider_id}
        return found & set(provider_ids)

    async def import_transactions(
        self,
        *,
        engagement_id: str,
        records: list[dict[str, Any]],
        created_by: str,
    ) -> list[str]:
        transactions = await self._risk_service.import_transactions(
            engagement_id=engagement_id, records=records, created_by=created_by
        )
        return [t.id for t in transactions]


class RiskServiceRuleScan:
    """``RuleScanPort`` via ``RiskService.scan_for_anomalies`` — the engine
    dedupes against still-open anomalies itself. Transaction dates are looked
    up for the cost-of-waiting figure."""

    def __init__(self, *, session: AsyncSession, risk_service: RiskService) -> None:
        self._session = session
        self._risk_service = risk_service

    async def scan(self, *, engagement_id: str) -> list[NewAnomaly]:
        anomalies = await self._risk_service.scan_for_anomalies(engagement_id=engagement_id)
        txn_ids = [a.transaction_id for a in anomalies if a.transaction_id]
        dates: dict[str, Any] = {}
        if txn_ids:
            result = await self._session.execute(
                text("SELECT id, transaction_date FROM risk.transactions " "WHERE id = ANY(:ids)"),
                {"ids": [UUID(t) for t in txn_ids]},
            )
            dates = {str(row.id): row.transaction_date for row in result.all()}
        return [
            NewAnomaly(
                id=a.id,
                anomaly_type=a.anomaly_type.value,
                severity=a.severity.value,
                status=a.status.value,
                transaction_id=a.transaction_id,
                transaction_date=(dates.get(a.transaction_id) if a.transaction_id else None),
                detected_at=a.detected_at,
                details=dict(a.details),
            )
            for a in anomalies
        ]


class RiskAnomalyReader:
    """``AnomalyReader`` — read-only SQL over ``risk.anomalies`` joined to
    ``risk.transactions`` (the same raw-SQL read precedent the dashboards data
    source sets). Dispositions go through Risk's own endpoint, never here."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_anomalies(
        self, *, engagement_id: str, anomaly_ids: list[str]
    ) -> list[NewAnomaly]:
        if not anomaly_ids:
            return []
        result = await self._session.execute(
            text(
                f"SELECT {_ANOMALY_COLUMNS} FROM risk.anomalies a "  # noqa: S608
                "LEFT JOIN risk.transactions t ON t.id = a.transaction_id "
                "WHERE a.engagement_id = :engagement_id AND a.id = ANY(:ids) "
                "ORDER BY a.detected_at DESC"
            ),
            {"engagement_id": UUID(engagement_id), "ids": [UUID(a) for a in anomaly_ids]},
        )
        return [_row_to_new_anomaly(row) for row in result.all()]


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


def build_accounting_sync_service(
    *, session: AsyncSession, settings: Settings
) -> AccountingSyncService:
    """Builds the Accounting Sync service with its Risk bridges wired. A
    token cipher is wired per provider only when its Fernet key is
    configured — without one, connecting refuses cleanly instead of storing
    a token in the clear; every other endpoint keeps working."""
    risk_service = get_risk_service(session, settings=settings, bearer_token=None)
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
        transaction_sink=RiskServiceTransactionSink(session=session, risk_service=risk_service),
        rule_scan=RiskServiceRuleScan(session=session, risk_service=risk_service),
        anomaly_reader=RiskAnomalyReader(session),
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
