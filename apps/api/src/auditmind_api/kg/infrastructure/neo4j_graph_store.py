"""Adapter for the ``GraphStore`` port: Neo4j itself.

**Security note, the one genuinely novel risk this context introduces**: every other bounded
context's isolation guarantee comes from Postgres Row-Level Security — the database itself refuses
to return or accept a row outside the caller's engagement, proven directly in each context's own
``test_*_rls.py``. Neo4j has no equivalent mechanism: every node carries an ``engagement_id``
property because Neo4j has no native row-level security equivalent. That means isolation here is
an application-code guarantee, not a database one — every single Cypher query below filters on
``engagement_id`` as part of the node pattern itself
(``MATCH (v:Vendor {id: $vendor_id, engagement_id: $engagement_id})``), never as an afterthought
post-filter, so a caller who guesses another engagement's vendor id gets a genuine "not found"
(zero rows), the same observable behavior Postgres RLS produces — proven directly by
``tests/integration/test_knowledge_graph_isolation.py`` rather than assumed to be equivalent.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from neo4j import AsyncDriver
from neo4j.exceptions import ServiceUnavailable, SessionExpired, TransientError

from auditmind_api.kg.domain.entities import (
    VendorEntity,
    VendorNetwork,
    VendorTransactionEdge,
    VendorTransactionSummary,
)
from auditmind_api.shared.resilience import CircuitBreaker, RetryPolicy, retry_async

# Failures that mean "Neo4j is down or restarting", as opposed to a bad query. Only these are
# retried and only these count toward opening the breaker.
NEO4J_UNAVAILABLE = (ServiceUnavailable, SessionExpired, TransientError, OSError)

neo4j_breaker = CircuitBreaker(
    "neo4j",
    failure_threshold=5,
    recovery_timeout_seconds=30.0,
    is_failure=lambda exc: isinstance(exc, NEO4J_UNAVAILABLE),
)
_RETRY = RetryPolicy(max_attempts=3, base_delay_seconds=0.3, max_delay_seconds=3.0)


class _ResilientSession:
    """Wraps a Neo4j session so ``run`` is retried with backoff and guarded by the breaker.
    Everything else (``async with``, ``close``) passes straight through."""

    def __init__(self, session: Any, breaker: CircuitBreaker) -> None:
        self._session = session
        self._breaker = breaker

    async def __aenter__(self) -> _ResilientSession:
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *exc_info: object) -> Any:
        return await self._session.__aexit__(*exc_info)

    async def run(self, query: Any, parameters: Any = None, **kwargs: Any) -> Any:
        return await retry_async(
            lambda: self._breaker.call(lambda: self._session.run(query, parameters, **kwargs)),
            policy=_RETRY,
            retry_on=NEO4J_UNAVAILABLE,
        )


class Neo4jGraphStore:
    def __init__(self, driver: AsyncDriver, *, breaker: CircuitBreaker | None = None) -> None:
        self._driver = driver
        self._breaker = breaker or neo4j_breaker

    def _session(self) -> _ResilientSession:
        return _ResilientSession(self._driver.session(), self._breaker)

    async def ensure_constraints(self) -> None:
        """Idempotent (``IF NOT EXISTS``) — called once at process startup (``main.py``'s
        lifespan), the closest equivalent Neo4j has to Alembic's ``upgrade head`` for the one
        thing this context needs enforced: a vendor/transaction id is only unique *within* an
        engagement, not globally, so the composite constraint includes ``engagement_id``."""
        async with self._session() as session:
            await session.run(
                "CREATE CONSTRAINT vendor_id_per_engagement IF NOT EXISTS "
                "FOR (v:Vendor) REQUIRE (v.id, v.engagement_id) IS UNIQUE"
            )
            await session.run(
                "CREATE CONSTRAINT transaction_id_per_engagement IF NOT EXISTS "
                "FOR (t:Transaction) REQUIRE (t.id, t.engagement_id) IS UNIQUE"
            )

    async def merge_vendor_and_transaction(
        self,
        *,
        engagement_id: str,
        vendor_id: str,
        vendor_name: str,
        normalized_name: str,
        transaction_id: str,
        amount: Decimal,
        currency: str,
        transaction_date: date,
        bank_account_last4: str | None = None,
        created_by: str | None = None,
        approved_by: str | None = None,
        created_date: date | None = None,
    ) -> None:
        async with self._session() as session:
            await session.run(
                """
                MERGE (v:Vendor {id: $vendor_id, engagement_id: $engagement_id})
                ON CREATE SET v.name = $vendor_name, v.normalized_name = $normalized_name,
                              v.bank_account_last4 = $bank_account_last4,
                              v.created_by = $created_by, v.approved_by = $approved_by,
                              v.created_date = $created_date
                ON MATCH SET v.bank_account_last4 = coalesce($bank_account_last4,
                                                              v.bank_account_last4),
                             v.created_by = coalesce($created_by, v.created_by),
                             v.approved_by = coalesce($approved_by, v.approved_by),
                             v.created_date = coalesce($created_date, v.created_date)
                MERGE (t:Transaction {id: $transaction_id, engagement_id: $engagement_id})
                ON CREATE SET t.amount = $amount, t.currency = $currency, t.date = $transaction_date
                MERGE (t)-[:PAID]->(v)
                """,
                vendor_id=vendor_id,
                engagement_id=engagement_id,
                vendor_name=vendor_name,
                normalized_name=normalized_name,
                transaction_id=transaction_id,
                # Stored as a string, not a native float — Neo4j has no arbitrary-precision
                # decimal type, and a monetary amount silently losing precision through a float
                # round-trip is exactly the kind of "cosmetic-looking but not cosmetic" bug this
                # codebase's ingestion cleaning stage already refuses to accept for the same
                # reason (see ingestion/infrastructure's own currency-formatting discipline).
                # Postgres's `risk.transactions.amount` (Numeric(18,2)) remains the system of
                # record for the exact value; this graph is an investigative read model, not the
                # ledger.
                amount=str(amount),
                currency=currency,
                transaction_date=transaction_date,
                # First-seen wins via the coalesce above; a later transaction for the same
                # vendor fills a missing attribute but never overwrites one already stored.
                # Only the last four digits of a bank account ever reach the graph.
                bank_account_last4=bank_account_last4,
                created_by=created_by,
                approved_by=approved_by,
                created_date=created_date,
            )

    async def list_vendors(self, *, engagement_id: str) -> list[VendorEntity]:
        async with self._session() as session:
            result = await session.run(
                """
                MATCH (v:Vendor {engagement_id: $engagement_id})<-[:PAID]-(t:Transaction
                      {engagement_id: $engagement_id})
                RETURN v.id AS id, v.name AS name, v.normalized_name AS normalized_name,
                       v.bank_account_last4 AS bank_account_last4,
                       v.created_by AS created_by, v.approved_by AS approved_by,
                       v.created_date AS created_date,
                       t.amount AS amount, t.currency AS currency
                """,
                engagement_id=engagement_id,
            )
            records = [record async for record in result]

        by_vendor: dict[str, dict[str, Any]] = {}
        for record in records:
            vendor_id = record["id"]
            entry = by_vendor.setdefault(
                vendor_id,
                {
                    "name": record["name"],
                    "normalized_name": record["normalized_name"],
                    "bank_account_last4": record["bank_account_last4"],
                    "created_by": record["created_by"],
                    "approved_by": record["approved_by"],
                    "created_date": record["created_date"],
                    "transaction_count": 0,
                    "total_amount_by_currency": defaultdict(Decimal),
                },
            )
            entry["transaction_count"] += 1
            entry["total_amount_by_currency"][record["currency"]] += Decimal(record["amount"])

        return [
            VendorEntity(
                id=vendor_id,
                engagement_id=engagement_id,
                name=entry["name"],
                normalized_name=entry["normalized_name"],
                transaction_count=entry["transaction_count"],
                total_amount_by_currency=dict(entry["total_amount_by_currency"]),
                bank_account_last4=entry["bank_account_last4"],
                created_by=entry["created_by"],
                approved_by=entry["approved_by"],
                created_date=(
                    entry["created_date"].to_native() if entry["created_date"] is not None else None
                ),
            )
            for vendor_id, entry in by_vendor.items()
        ]

    async def list_vendor_transactions(self, *, engagement_id: str) -> list[VendorTransactionEdge]:
        """Every PAID edge in one query — the graph endpoint's vendor/transaction
        half. Ordered deterministically (vendor name, then transaction date) so the
        graph's node cap cuts the same nodes every time for the same data."""
        async with self._session() as session:
            result = await session.run(
                """
                MATCH (t:Transaction {engagement_id: $engagement_id})-[:PAID]->
                      (v:Vendor {engagement_id: $engagement_id})
                RETURN v.id AS vendor_id, v.name AS vendor_name,
                       t.id AS transaction_id, t.amount AS amount,
                       t.currency AS currency, t.date AS transaction_date
                ORDER BY v.name, t.date
                """,
                engagement_id=engagement_id,
            )
            records = [record async for record in result]

        return [
            VendorTransactionEdge(
                vendor_id=record["vendor_id"],
                vendor_name=record["vendor_name"],
                transaction_id=record["transaction_id"],
                amount=Decimal(record["amount"]),
                currency=record["currency"],
                transaction_date=record["transaction_date"].to_native(),
            )
            for record in records
        ]

    async def get_vendor_network(
        self, *, engagement_id: str, vendor_id: str
    ) -> VendorNetwork | None:
        async with self._session() as session:
            result = await session.run(
                """
                MATCH (v:Vendor {id: $vendor_id, engagement_id: $engagement_id})
                OPTIONAL MATCH (v)<-[:PAID]-(t:Transaction {engagement_id: $engagement_id})
                RETURN v.id AS id, v.name AS name, v.normalized_name AS normalized_name,
                       v.bank_account_last4 AS bank_account_last4,
                       v.created_by AS created_by, v.approved_by AS approved_by,
                       v.created_date AS created_date,
                       t.id AS transaction_id, t.amount AS amount, t.currency AS currency,
                       t.date AS transaction_date
                """,
                vendor_id=vendor_id,
                engagement_id=engagement_id,
            )
            records = [record async for record in result]

        if not records:
            return None  # v itself never matched — either it doesn't exist, or belongs to
            # another engagement, both of which must be indistinguishable to the caller.

        transactions = [
            VendorTransactionSummary(
                transaction_id=record["transaction_id"],
                amount=Decimal(record["amount"]),
                currency=record["currency"],
                transaction_date=record["transaction_date"].to_native(),
            )
            for record in records
            if record["transaction_id"] is not None  # OPTIONAL MATCH found no transactions
        ]
        total_by_currency: dict[str, Decimal] = defaultdict(Decimal)
        for txn in transactions:
            total_by_currency[txn.currency] += txn.amount

        vendor = VendorEntity(
            id=records[0]["id"],
            engagement_id=engagement_id,
            name=records[0]["name"],
            normalized_name=records[0]["normalized_name"],
            transaction_count=len(transactions),
            total_amount_by_currency=dict(total_by_currency),
            bank_account_last4=records[0]["bank_account_last4"],
            created_by=records[0]["created_by"],
            approved_by=records[0]["approved_by"],
            created_date=(
                records[0]["created_date"].to_native()
                if records[0]["created_date"] is not None
                else None
            ),
        )
        return VendorNetwork(vendor=vendor, transactions=transactions)
