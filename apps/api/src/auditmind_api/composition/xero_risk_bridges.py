"""Composition root — wiring that spans bounded contexts.

This package sits *outside* every bounded context (and outside the
import-linter containers, exactly like ``auditmind_api.main``): it is the one
place allowed to know about two contexts at once, so it can adapt one
context's public service to another context's port. No bounded context
imports this package's internals back, and nothing in here contains business
logic of its own — only adapters and factories.

Why the Xero Risk bridges live here and nowhere else: ``xero_sync`` needs
the rule engine (run the scan over newly synced transactions) and Risk's
DQ-checked import, but the import-linter contract puts all contexts in one
layer — no context may import another. The ports-only rule every context
follows says a context that needs another context's data defines its own
minimal port; these adapters are the implementations of those ports, built
where cross-context knowledge is allowed to live: the composition root.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.interface.dependencies import get_risk_service
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.settings import Settings
from auditmind_api.xero_sync.application.services import XeroSyncConfig, XeroSyncService
from auditmind_api.xero_sync.domain.ports import NewAnomaly
from auditmind_api.xero_sync.infrastructure.repository import PostgresXeroSyncRepository
from auditmind_api.xero_sync.infrastructure.token_cipher import FernetXeroTokenCipher
from auditmind_api.xero_sync.infrastructure.xero_client import (
    HttpxXeroApiClient,
    XeroClientConfig,
)

_ANOMALY_COLUMNS = (
    "a.id AS id, a.anomaly_type AS anomaly_type, a.severity AS severity, "
    "a.status AS status, a.transaction_id AS transaction_id, "
    "a.detected_at AS detected_at, a.details AS details, "
    "t.transaction_date AS transaction_date"
)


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

    Dedupe reads ``risk.transactions.raw_payload`` for the Xero ids this sync
    wrote there; the import itself goes through
    ``RiskService.import_transactions``, so the DQ report and audit record
    that import produces are Risk's own, not a re-implementation here.
    """

    def __init__(self, *, session: AsyncSession, risk_service: RiskService) -> None:
        self._session = session
        self._risk_service = risk_service

    async def existing_xero_ids(self, *, engagement_id: str, xero_ids: list[str]) -> set[str]:
        if not xero_ids:
            return set()
        result = await self._session.execute(
            text(
                "SELECT raw_payload->>'xero_invoice_id' AS invoice_id, "
                "raw_payload->>'xero_bank_transaction_id' AS bank_id "
                "FROM risk.transactions "
                "WHERE engagement_id = :engagement_id AND source_system = 'xero'"
            ),
            {"engagement_id": UUID(engagement_id)},
        )
        found: set[str] = set()
        for row in result.all():
            if row.invoice_id:
                found.add(str(row.invoice_id))
            if row.bank_id:
                found.add(str(row.bank_id))
        return found & set(xero_ids)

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
            {
                "engagement_id": UUID(engagement_id),
                "ids": [UUID(a) for a in anomaly_ids],
            },
        )
        return [_row_to_new_anomaly(row) for row in result.all()]


def build_xero_sync_service(*, session: AsyncSession, settings: Settings) -> XeroSyncService:
    """Builds the Xero sync service with its Risk bridges wired. The token
    cipher is wired only when a Fernet key is configured — without one,
    connecting refuses cleanly (see ``XeroSyncService``) instead of storing
    a token in the clear; every other endpoint keeps working."""
    try:
        token_cipher = (
            FernetXeroTokenCipher(settings.xero_token_encryption_key)
            if settings.xero_token_encryption_key
            else None
        )
    except Exception:
        token_cipher = None
    risk_service = get_risk_service(session, settings=settings, bearer_token=None)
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
        transaction_sink=RiskServiceTransactionSink(session=session, risk_service=risk_service),
        rule_scan=RiskServiceRuleScan(session=session, risk_service=risk_service),
        anomaly_reader=RiskAnomalyReader(session),
        audit_recorder=PostgresAuditTrailRecorder(session),
        config=XeroSyncConfig(
            client_id=settings.xero_client_id,
            client_secret=settings.xero_client_secret,
            redirect_uri=settings.xero_redirect_uri,
            webhook_key=settings.xero_webhook_key,
        ),
    )
