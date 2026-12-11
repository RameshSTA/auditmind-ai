"""Adapter for the ``AuditTrailRecorder`` port.

Thin re-export of the single shared implementation
(``auditmind_api.shared.audit_recorder.PostgresAuditTrailRecorder``) — kept
here so this context's own ``interface/dependencies.py`` keeps importing from
its own ``infrastructure/`` layer, and so the per-context audit-recorder
import path does not change. See ``shared/audit_recorder.py`` for why one
shared copy is safe (raw-SQL boundary, no cross-context import).
"""

from __future__ import annotations

from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder

__all__ = ["PostgresAuditTrailRecorder"]
