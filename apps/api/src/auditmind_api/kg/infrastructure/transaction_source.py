"""Adapter for the ``TransactionSource`` port: reads ``risk.transactions`` without importing
``risk``'s ORM model (same raw-SQL boundary convention as ``reporting``'s ``chunk_lookup.py`` and
``retrieval``'s ``chunk_text_source.py``).

Extracts ``vendor_name`` from ``raw_payload`` (a JSONB column ``risk`` owns) via Postgres's
``->>`` operator — the same key ``risk/application/rules.py``'s duplicate-payment check already
reads, per that module's own documented convention (``Transaction.raw_payload``'s docstring).
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.kg.domain.entities import VendorTestRecord
from auditmind_api.kg.domain.ports import TransactionForResolution


class PostgresTransactionSource:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_transactions_with_vendor(
        self, *, engagement_id: str
    ) -> list[TransactionForResolution]:
        result = await self._session.execute(
            text(
                "SELECT id, raw_payload ->> 'vendor_name' AS vendor_name, amount, currency, "
                "       transaction_date, "
                "       raw_payload ->> 'bank_account' AS bank_account, "
                "       raw_payload ->> 'vendor_created_by' AS created_by, "
                "       raw_payload ->> 'approved_by' AS approved_by, "
                "       raw_payload ->> 'vendor_created_date' AS created_date "
                "FROM risk.transactions "
                "WHERE engagement_id = :engagement_id "
                "  AND trim(raw_payload ->> 'vendor_name') IS NOT NULL "
                "  AND trim(raw_payload ->> 'vendor_name') != ''"
            ),
            {"engagement_id": engagement_id},
        )
        transactions: list[TransactionForResolution] = []
        for row in result.all():
            # Same parsing convention as PostgresVendorAttributeSource below:
            # a malformed creation date is dropped, never fatal to resolution.
            created: date | None = None
            if row.created_date:
                try:
                    created = date.fromisoformat(str(row.created_date).strip())
                except ValueError:
                    created = None
            transactions.append(
                TransactionForResolution(
                    transaction_id=str(row.id),
                    vendor_name=row.vendor_name,
                    amount=row.amount,
                    currency=row.currency,
                    transaction_date=row.transaction_date,
                    bank_account=row.bank_account,
                    created_by=row.created_by,
                    approved_by=row.approved_by,
                    created_date=created,
                )
            )
        return transactions


class PostgresVendorAttributeSource:
    """Adapter for the ``VendorAttributeSource`` port: one row per normalized
    vendor, with the master-data attributes the graph tests need, read from
    ``risk.transactions``' raw payloads. The vendor id is the resolved
    Neo4j entity id when resolution has run (joined through
    ``kg.entity_resolution_map``), else a stable ``vendor:<normalized name>``
    fallback — the tests key exceptions by vendor identity within one run,
    and the fallback is deterministic for the same data."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_vendor_attributes(self, *, engagement_id: str) -> list[VendorTestRecord]:
        result = await self._session.execute(
            text(
                "SELECT lower(btrim(raw_payload ->> 'vendor_name')) AS normalized_name, "
                "  (array_agg(raw_payload ->> 'vendor_name' "
                "     ORDER BY transaction_date, id))[1] AS vendor_name, "
                "  (array_agg(raw_payload ->> 'bank_account' "
                "     ORDER BY transaction_date, id) "
                "     FILTER (WHERE btrim(raw_payload ->> 'bank_account') <> ''))[1] "
                "     AS bank_account, "
                "  (array_agg(raw_payload ->> 'vendor_created_by' "
                "     ORDER BY transaction_date, id) "
                "     FILTER (WHERE btrim(raw_payload ->> 'vendor_created_by') <> ''))[1] "
                "     AS created_by, "
                "  (array_agg(raw_payload ->> 'approved_by' "
                "     ORDER BY transaction_date, id) "
                "     FILTER (WHERE btrim(raw_payload ->> 'approved_by') <> ''))[1] "
                "     AS approved_by, "
                "  MIN(raw_payload ->> 'vendor_created_date') AS created_date, "
                "  MIN(transaction_date) AS first_payment_date, "
                "  (array_agg(amount ORDER BY transaction_date, id))[1] "
                "     AS first_payment_amount, "
                "  (array_agg(id ORDER BY transaction_date, id))[1] "
                "     AS first_payment_transaction_id, "
                "  MAX(transaction_date) AS last_payment_date, "
                "  COUNT(*) AS payment_count, "
                "  MIN(resolved.neo4j_entity_id::text) AS vendor_id "  # PG has no min(uuid)
                "FROM risk.transactions t "
                "LEFT JOIN ("
                "  SELECT DISTINCT ON (ec.normalized_name) ec.normalized_name, "
                "    erm.neo4j_entity_id "
                "  FROM kg.entity_candidates ec "
                "  JOIN kg.entity_resolution_map erm ON erm.candidate_id = ec.id "
                "  WHERE ec.engagement_id = :engagement_id "
                "  ORDER BY ec.normalized_name"
                ") resolved ON resolved.normalized_name = "
                "  lower(btrim(t.raw_payload ->> 'vendor_name')) "
                "WHERE t.engagement_id = :engagement_id "
                "  AND btrim(t.raw_payload ->> 'vendor_name') <> '' "
                "GROUP BY lower(btrim(raw_payload ->> 'vendor_name')) "
                "ORDER BY lower(btrim(raw_payload ->> 'vendor_name'))"
            ),
            {"engagement_id": engagement_id},
        )
        records: list[VendorTestRecord] = []
        for row in result.all():
            created: date | None = None
            if row.created_date:
                try:
                    created = date.fromisoformat(str(row.created_date).strip())
                except ValueError:
                    created = None
            records.append(
                VendorTestRecord(
                    vendor_id=(
                        str(row.vendor_id)
                        if row.vendor_id is not None
                        else f"vendor:{row.normalized_name}"
                    ),
                    vendor_name=row.vendor_name,
                    bank_account=row.bank_account,
                    created_by=row.created_by,
                    approved_by=row.approved_by,
                    created_date=created,
                    first_payment_date=row.first_payment_date,
                    first_payment_amount=row.first_payment_amount,
                    first_payment_transaction_id=(
                        str(row.first_payment_transaction_id)
                        if row.first_payment_transaction_id is not None
                        else None
                    ),
                    last_payment_date=row.last_payment_date,
                    payment_count=int(row.payment_count),
                )
            )
        return records
