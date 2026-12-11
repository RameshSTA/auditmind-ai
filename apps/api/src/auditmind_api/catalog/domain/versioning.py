"""Hash-chaining for immutable asset versions (``catalog.asset_versions``).

Pure functions — no SQL, no framework — the same construction as the audit
trail's chain (``shared.hash_chain``), scoped per asset instead of per
engagement: each version's ``entry_hash`` covers its snapshot plus the
previous version's hash, so editing, reordering or deleting any version
breaks every later hash. The chain is verified by recomputation, never by
trusting a stored flag.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

#: The previous-hash of an asset's first version.
GENESIS_PREV_HASH = "0" * 64


def canonical_version_payload(
    *,
    prev_hash: str,
    asset_id: str,
    version_no: int,
    snapshot: dict[str, Any],
    created_at: datetime,
) -> dict[str, Any]:
    return {
        "prev_hash": prev_hash,
        "asset_id": asset_id,
        "version_no": version_no,
        "snapshot": snapshot,
        "created_at": created_at.isoformat(),
    }


def compute_content_hash(snapshot: dict[str, Any]) -> str:
    """The snapshot alone, canonically serialised — so two identical
    snapshots hash identically regardless of key order."""
    canonical = json.dumps(
        snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_version_hash(
    *,
    prev_hash: str,
    asset_id: str,
    version_no: int,
    snapshot: dict[str, Any],
    created_at: datetime,
) -> str:
    payload = canonical_version_payload(
        prev_hash=prev_hash,
        asset_id=asset_id,
        version_no=version_no,
        snapshot=snapshot,
        created_at=created_at,
    )
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_version_chain(versions: list[dict[str, Any]]) -> bool:
    """Recomputes a per-asset chain, oldest first. ``versions`` are dicts
    with ``prev_hash``, ``entry_hash``, ``asset_id``, ``version_no``,
    ``snapshot`` and ``created_at``. An empty chain is intact (nothing to
    break); a chain whose first version does not link to the genesis hash,
    whose links do not chain, or whose stored hash does not recompute, is
    not. ``created_at`` may be a datetime or an ISO string."""
    previous = GENESIS_PREV_HASH
    for version in versions:
        if version["prev_hash"] != previous:
            return False
        created_at = version["created_at"]
        if isinstance(created_at, str):
            created_at = datetime.fromisoformat(created_at)
        recomputed = compute_version_hash(
            prev_hash=version["prev_hash"],
            asset_id=str(version["asset_id"]),
            version_no=int(version["version_no"]),
            snapshot=dict(version["snapshot"]),
            created_at=created_at,
        )
        if recomputed != version["entry_hash"]:
            return False
        previous = str(version["entry_hash"])
    return True
