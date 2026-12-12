"""Thin re-export of the shared audit recorder — see
``auditmind_api.shared.audit_recorder`` for the single implementation. Every
bounded context keeps its own import path so the layering contract
(application depends on its own context's infrastructure, never another
context's) holds without duplicating the recorder.
"""

from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder

__all__ = ["PostgresAuditTrailRecorder"]
