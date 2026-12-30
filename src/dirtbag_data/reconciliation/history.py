"""Historical Data System - Phase 7: versioning, change tracking, audit trail.

Spec §24-25: never UPDATE without preserving previous value.
Every change to canonical route creates a history entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection


@dataclass
class HistoryEntry:
    """A single historical change to a canonical route field."""
    route_id: str
    field_name: str
    old_value: str | None
    new_value: str | None
    changed_at: datetime
    source_observation_id: str | None
    change_reason: str | None = None


# SQL for history tables (to be run as migration)
HISTORY_TABLES_SQL = """
-- Grade history
CREATE TABLE IF NOT EXISTS route_grade_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL DEFAULT 'grade_value',
    old_value TEXT,
    new_value TEXT NOT NULL,
    old_system TEXT,
    new_system TEXT NOT NULL,
    old_normalized TEXT,
    new_normalized TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_observation_id UUID REFERENCES source_observations(id),
    change_reason TEXT,
    confidence NUMERIC(4,3)
);
CREATE INDEX IF NOT EXISTS ix_route_grade_history_route_id ON route_grade_history(route_id);
CREATE INDEX IF NOT EXISTS ix_route_grade_history_changed_at ON route_grade_history(changed_at);

-- Length history
CREATE TABLE IF NOT EXISTS route_length_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL DEFAULT 'length_m',
    old_value NUMERIC(6,1),
    new_value NUMERIC(6,1) NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_observation_id UUID REFERENCES source_observations(id),
    change_reason TEXT,
    confidence NUMERIC(4,3)
);
CREATE INDEX IF NOT EXISTS ix_route_length_history_route_id ON route_length_history(route_id);

-- Name history
CREATE TABLE IF NOT EXISTS route_name_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL DEFAULT 'name',
    old_value TEXT,
    new_value TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_observation_id UUID REFERENCES source_observations(id),
    change_reason TEXT,
    confidence NUMERIC(4,3)
);
CREATE INDEX IF NOT EXISTS ix_route_name_history_route_id ON route_name_history(route_id);

-- Status history
CREATE TABLE IF NOT EXISTS route_status_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL DEFAULT 'status',
    old_value TEXT,
    new_value TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_observation_id UUID REFERENCES source_observations(id),
    change_reason TEXT,
    confidence NUMERIC(4,3)
);
CREATE INDEX IF NOT EXISTS ix_route_status_history_route_id ON route_status_history(route_id);

-- Alternative names history (JSONB array changes)
CREATE TABLE IF NOT EXISTS route_alternative_names_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL DEFAULT 'alternative_names',
    old_value JSONB,
    new_value JSONB NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_observation_id UUID REFERENCES source_observations(id),
    change_reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_route_alt_names_history_route_id ON route_alternative_names_history(route_id);

-- Generic field history (for any other field)
CREATE TABLE IF NOT EXISTS route_field_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_observation_id UUID REFERENCES source_observations(id),
    change_reason TEXT,
    confidence NUMERIC(4,3)
);
CREATE INDEX IF NOT EXISTS ix_route_field_history_route_id ON route_field_history(route_id);
"""


def create_history_tables(conn: Connection) -> None:
    """Create all history tables (idempotent)."""
    conn.execute(text(HISTORY_TABLES_SQL))


def record_grade_change(
    conn: Connection,
    *,
    route_id: str,
    old_grade: str | None,
    old_system: str | None,
    old_normalized: str | None,
    new_grade: str,
    new_system: str,
    new_normalized: str,
    source_observation_id: str | None,
    change_reason: str,
    confidence: float | None = None,
) -> None:
    """Record a grade change in history."""
    conn.execute(
        text("""
            INSERT INTO route_grade_history (
                route_id, field_name,
                old_value, old_system, old_normalized,
                new_value, new_system, new_normalized,
                changed_at, source_observation_id, change_reason, confidence
            ) VALUES (
                :route_id, 'grade_value',
                :old_grade, :old_system, :old_normalized,
                :new_grade, :new_system, :new_normalized,
                now(), :source_obs_id, :reason, :conf
            )
        """),
        {
            "route_id": route_id,
            "old_grade": old_grade,
            "old_system": old_system,
            "old_normalized": old_normalized,
            "new_grade": new_grade,
            "new_system": new_system,
            "new_normalized": new_normalized,
            "source_obs_id": source_observation_id,
            "reason": change_reason,
            "conf": confidence,
        }
    )


def record_length_change(
    conn: Connection,
    *,
    route_id: str,
    old_length: float | None,
    new_length: float,
    source_observation_id: str | None,
    change_reason: str,
    confidence: float | None = None,
) -> None:
    """Record a length change in history."""
    conn.execute(
        text("""
            INSERT INTO route_length_history (
                route_id, field_name,
                old_value, new_value,
                changed_at, source_observation_id, change_reason, confidence
            ) VALUES (
                :route_id, 'length_m',
                :old_length, :new_length,
                now(), :source_obs_id, :reason, :conf
            )
        """),
        {
            "route_id": route_id,
            "old_length": old_length,
            "new_length": new_length,
            "source_obs_id": source_observation_id,
            "reason": change_reason,
            "conf": confidence,
        }
    )


def record_name_change(
    conn: Connection,
    *,
    route_id: str,
    old_name: str | None,
    new_name: str,
    source_observation_id: str | None,
    change_reason: str,
    confidence: float | None = None,
) -> None:
    """Record a name change in history."""
    conn.execute(
        text("""
            INSERT INTO route_name_history (
                route_id, field_name,
                old_value, new_value,
                changed_at, source_observation_id, change_reason, confidence
            ) VALUES (
                :route_id, 'name',
                :old_name, :new_name,
                now(), :source_obs_id, :reason, :conf
            )
        """),
        {
            "route_id": route_id,
            "old_name": old_name,
            "new_name": new_name,
            "source_obs_id": source_observation_id,
            "reason": change_reason,
            "conf": confidence,
        }
    )


def record_status_change(
    conn: Connection,
    *,
    route_id: str,
    old_status: str | None,
    new_status: str,
    source_observation_id: str | None,
    change_reason: str,
    confidence: float | None = None,
) -> None:
    """Record a status change in history."""
    conn.execute(
        text("""
            INSERT INTO route_status_history (
                route_id, field_name,
                old_value, new_value,
                changed_at, source_observation_id, change_reason, confidence
            ) VALUES (
                :route_id, 'status',
                :old_status, :new_status,
                now(), :source_obs_id, :reason, :conf
            )
        """),
        {
            "route_id": route_id,
            "old_status": old_status,
            "new_status": new_status,
            "source_obs_id": source_observation_id,
            "reason": change_reason,
            "conf": confidence,
        }
    )


def record_alternative_names_change(
    conn: Connection,
    *,
    route_id: str,
    old_names: list[str] | None,
    new_names: list[str],
    source_observation_id: str | None,
    change_reason: str,
) -> None:
    """Record alternative names array change in history."""
    import json
    conn.execute(
        text("""
            INSERT INTO route_alternative_names_history (
                route_id, field_name,
                old_value, new_value,
                changed_at, source_observation_id, change_reason
            ) VALUES (
                :route_id, 'alternative_names',
                :old_names, :new_names,
                now(), :source_obs_id, :reason
            )
        """),
        {
            "route_id": route_id,
            "old_names": json.dumps(old_names) if old_names is not None else None,
            "new_names": json.dumps(new_names),
            "source_obs_id": source_observation_id,
            "reason": change_reason,
        }
    )


def record_generic_field_change(
    conn: Connection,
    *,
    route_id: str,
    field_name: str,
    old_value: str | None,
    new_value: str,
    source_observation_id: str | None,
    change_reason: str,
    confidence: float | None = None,
) -> None:
    """Record any other field change in generic history table."""
    conn.execute(
        text("""
            INSERT INTO route_field_history (
                route_id, field_name,
                old_value, new_value,
                changed_at, source_observation_id, change_reason, confidence
            ) VALUES (
                :route_id, :field_name,
                :old_value, :new_value,
                now(), :source_obs_id, :reason, :conf
            )
        """),
        {
            "route_id": route_id,
            "field_name": field_name,
            "old_value": old_value,
            "new_value": new_value,
            "source_obs_id": source_observation_id,
            "reason": change_reason,
            "conf": confidence,
        }
    )


def get_route_history(
    conn: Connection,
    route_id: str,
    *,
    field: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Get consolidated history for a route across all history tables."""
    tables = {
        "grade": "route_grade_history",
        "length": "route_length_history",
        "name": "route_name_history",
        "status": "route_status_history",
        "alternative_names": "route_alternative_names_history",
        "generic": "route_field_history",
    }

    if field and field not in tables:
        return []

    target_tables = [tables[field]] if field else list(tables.values())

    results = []
    for table in target_tables:
        # Build query dynamically based on table schema
        if table == "route_grade_history":
            query = text(f"""
                SELECT 'grade' as field, field_name, old_value, new_value,
                       old_system, new_system, old_normalized, new_normalized,
                       changed_at, source_observation_id, change_reason, confidence
                FROM {table}
                WHERE route_id = :route_id
                ORDER BY changed_at DESC
                LIMIT :limit
            """)
        elif table == "route_length_history":
            query = text(f"""
                SELECT 'length' as field, field_name, old_value::text, new_value::text,
                       NULL as old_system, NULL as new_system, NULL as old_normalized, NULL as new_normalized,
                       changed_at, source_observation_id, change_reason, confidence
                FROM {table}
                WHERE route_id = :route_id
                ORDER BY changed_at DESC
                LIMIT :limit
            """)
        elif table == "route_name_history":
            query = text(f"""
                SELECT 'name' as field, field_name, old_value, new_value,
                       NULL, NULL, NULL, NULL,
                       changed_at, source_observation_id, change_reason, confidence
                FROM {table}
                WHERE route_id = :route_id
                ORDER BY changed_at DESC
                LIMIT :limit
            """)
        elif table == "route_status_history":
            query = text(f"""
                SELECT 'status' as field, field_name, old_value, new_value,
                       NULL, NULL, NULL, NULL,
                       changed_at, source_observation_id, change_reason, confidence
                FROM {table}
                WHERE route_id = :route_id
                ORDER BY changed_at DESC
                LIMIT :limit
            """)
        elif table == "route_alternative_names_history":
            query = text(f"""
                SELECT 'alternative_names' as field, field_name, old_value::text, new_value::text,
                       NULL, NULL, NULL, NULL,
                       changed_at, source_observation_id, change_reason, NULL as confidence
                FROM {table}
                WHERE route_id = :route_id
                ORDER BY changed_at DESC
                LIMIT :limit
            """)
        else:  # route_field_history
            query = text(f"""
                SELECT 'generic' as field, field_name, old_value, new_value,
                       NULL, NULL, NULL, NULL,
                       changed_at, source_observation_id, change_reason, confidence
                FROM {table}
                WHERE route_id = :route_id
                ORDER BY changed_at DESC
                LIMIT :limit
            """)

        rows = conn.execute(query, {"route_id": route_id, "limit": limit}).mappings().all()
        results.extend([dict(r) for r in rows])

    # Sort by changed_at descending
    results.sort(key=lambda x: x["changed_at"], reverse=True)
    return results[:limit]


def get_field_history_summary(
    conn: Connection,
    route_id: str,
) -> dict[str, int]:
    """Get count of changes per field for a route."""
    tables = {
        "grade": "route_grade_history",
        "length": "route_length_history",
        "name": "route_name_history",
        "status": "route_status_history",
        "alternative_names": "route_alternative_names_history",
        "generic": "route_field_history",
    }

    summary = {}
    for field, table in tables.items():
        count = conn.execute(
            text(f"SELECT COUNT(*) FROM {table} WHERE route_id = :route_id"),
            {"route_id": route_id}
        ).scalar()
        summary[field] = count or 0

    return summary