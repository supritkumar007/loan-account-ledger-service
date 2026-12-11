"""Immutable audit trail recording who changed what and when."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with microsecond precision."""
    return datetime.now(timezone.utc).isoformat()


def record_audit_log(
    conn: sqlite3.Connection,
    *,
    actor_id: str,
    actor_role: str,
    action: str,
    entity_type: str,
    entity_id: str,
    before_state: dict[str, Any] | None = None,
    after_state: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    timestamp: str | None = None,
) -> str:
    """Append an immutable audit record inside the active DB transaction."""
    audit_id = f"aud_{uuid.uuid4().hex[:16]}"
    ts = timestamp or utc_now_iso()
    conn.execute(
        """
        INSERT INTO audit_logs (
            audit_id, timestamp, actor_id, actor_role, action,
            entity_type, entity_id, before_state, after_state, metadata
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            audit_id,
            ts,
            actor_id,
            actor_role,
            action,
            entity_type,
            entity_id,
            json.dumps(before_state, sort_keys=True) if before_state is not None else None,
            json.dumps(after_state, sort_keys=True) if after_state is not None else None,
            json.dumps(metadata, sort_keys=True) if metadata is not None else None,
        ),
    )
    return audit_id
