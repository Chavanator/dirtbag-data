"""Tests for historical data system (Phase 7)."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

from dirtbag_data.config import load_settings
from dirtbag_data.reconciliation import (
    create_history_tables,
    get_field_history_summary,
    get_route_history,
    record_alternative_names_change,
    record_grade_change,
    record_length_change,
    record_name_change,
    record_status_change,
)


@pytest.fixture
def db_conn():
    """Provide a database connection with history tables created."""
    settings = load_settings()
    engine = create_engine(settings.database.url)
    with engine.begin() as conn:
        create_history_tables(conn)
        yield conn
    engine.dispose()


@pytest.fixture
def test_route(db_conn):
    """Create a fresh test route for each test."""
    route_id = db_conn.execute(
        text("""
            INSERT INTO routes (sector_id, name, slug, discipline, status)
            SELECT id, 'Test Route ' || gen_random_uuid()::text, 'test-route-' || gen_random_uuid()::text, 'sport', 'active'
            FROM sectors LIMIT 1
            RETURNING id
        """)
    ).scalar()
    return str(route_id)


class TestHistoryTables:
    def test_tables_created(self, db_conn):
        conn = db_conn
        # Check all history tables exist
        tables = [
            "route_grade_history",
            "route_length_history",
            "route_name_history",
            "route_status_history",
            "route_alternative_names_history",
            "route_field_history",
        ]
        for table in tables:
            exists = conn.execute(
                text(f"SELECT to_regclass('public.{table}') IS NOT NULL")
            ).scalar()
            assert exists, f"Table {table} should exist"


class TestGradeHistory:
    def test_record_grade_change(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade="5.10a",
            old_system="yds",
            old_normalized="5.10a",
            new_grade="5.10b",
            new_system="yds",
            new_normalized="5.10b",
            source_observation_id=None,
            change_reason="reconciliation: majority vote",
            confidence=0.85,
        )

        # Verify
        history = get_route_history(conn, route_id, field="grade")
        assert len(history) == 1
        assert history[0]["field"] == "grade"
        assert history[0]["old_value"] == "5.10a"
        assert history[0]["new_value"] == "5.10b"
        assert history[0]["old_system"] == "yds"
        assert history[0]["new_system"] == "yds"
        # confidence comes back as Decimal
        assert float(history[0]["confidence"]) == 0.85

    def test_multiple_grade_changes(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        # First change
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade="5.10a",
            old_system="yds",
            old_normalized="5.10a",
            new_grade="5.10b",
            new_system="yds",
            new_normalized="5.10b",
            source_observation_id=None,
            change_reason="change 1",
            confidence=0.8,
        )
        # Second change
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade="5.10b",
            old_system="yds",
            old_normalized="5.10b",
            new_grade="5.10c",
            new_system="yds",
            new_normalized="5.10c",
            source_observation_id=None,
            change_reason="change 2",
            confidence=0.9,
        )

        history = get_route_history(conn, route_id, field="grade")
        assert len(history) == 2
        # Both entries should exist (order may vary if same timestamp)
        new_values = {h["new_value"] for h in history}
        assert new_values == {"5.10b", "5.10c"}
        # Check confidences
        confidences = {float(h["confidence"]) for h in history}
        assert confidences == {0.8, 0.9}


class TestLengthHistory:
    def test_record_length_change(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        record_length_change(
            conn,
            route_id=route_id,
            old_length=25.0,
            new_length=27.4,
            source_observation_id=None,
            change_reason="new measurement",
            confidence=0.9,
        )

        history = get_route_history(conn, route_id, field="length")
        assert len(history) == 1
        assert history[0]["field"] == "length"
        assert float(history[0]["old_value"]) == 25.0
        assert float(history[0]["new_value"]) == 27.4


class TestNameHistory:
    def test_record_name_change(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        record_name_change(
            conn,
            route_id=route_id,
            old_name="Old Name",
            new_name="New Name",
            source_observation_id=None,
            change_reason="canonicalization",
            confidence=0.95,
        )

        history = get_route_history(conn, route_id, field="name")
        assert len(history) == 1
        assert history[0]["field"] == "name"
        assert history[0]["old_value"] == "Old Name"
        assert history[0]["new_value"] == "New Name"


class TestStatusHistory:
    def test_record_status_change(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        record_status_change(
            conn,
            route_id=route_id,
            old_status="active",
            new_status="closed",
            source_observation_id=None,
            change_reason="source reports closed",
            confidence=0.8,
        )

        history = get_route_history(conn, route_id, field="status")
        assert len(history) == 1
        assert history[0]["field"] == "status"
        assert history[0]["old_value"] == "active"
        assert history[0]["new_value"] == "closed"


class TestAlternativeNamesHistory:
    def test_record_alternative_names_change(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        record_alternative_names_change(
            conn,
            route_id=route_id,
            old_names=["Old Alt"],
            new_names=["New Alt", "Another Alt"],
            source_observation_id=None,
            change_reason="added alias from source",
        )

        history = get_route_history(conn, route_id, field="alternative_names")
        assert len(history) == 1
        assert history[0]["field"] == "alternative_names"
        assert "New Alt" in history[0]["new_value"]
        assert "Another Alt" in history[0]["new_value"]


class TestConsolidatedHistory:
    def test_get_all_history(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        # Add changes to multiple fields
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade="5.10a",
            old_system="yds",
            old_normalized="5.10a",
            new_grade="5.10b",
            new_system="yds",
            new_normalized="5.10b",
            source_observation_id=None,
            change_reason="grade change",
            confidence=0.8,
        )
        record_length_change(
            conn,
            route_id=route_id,
            old_length=25.0,
            new_length=27.0,
            source_observation_id=None,
            change_reason="length change",
            confidence=0.9,
        )
        record_name_change(
            conn,
            route_id=route_id,
            old_name="Old",
            new_name="New",
            source_observation_id=None,
            change_reason="name change",
            confidence=0.95,
        )
        record_status_change(
            conn,
            route_id=route_id,
            old_status="active",
            new_status="closed",
            source_observation_id=None,
            change_reason="status change",
            confidence=0.85,
        )

        all_history = get_route_history(conn, route_id, limit=20)
        assert len(all_history) == 4

        fields = {h["field"] for h in all_history}
        assert fields == {"grade", "length", "name", "status"}

    def test_field_history_summary(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade="5.10a",
            old_system="yds",
            old_normalized="5.10a",
            new_grade="5.10b",
            new_system="yds",
            new_normalized="5.10b",
            source_observation_id=None,
            change_reason="change 1",
            confidence=0.8,
        )
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade="5.10b",
            old_system="yds",
            old_normalized="5.10b",
            new_grade="5.10c",
            new_system="yds",
            new_normalized="5.10c",
            source_observation_id=None,
            change_reason="change 2",
            confidence=0.9,
        )
        record_length_change(
            conn,
            route_id=route_id,
            old_length=25.0,
            new_length=27.0,
            source_observation_id=None,
            change_reason="length change",
            confidence=0.9,
        )

        summary = get_field_history_summary(conn, route_id)
        assert summary["grade"] == 2
        assert summary["length"] == 1
        assert summary["name"] == 0
        assert summary["status"] == 0


class TestCrossSystemGradeChange:
    def test_record_cross_system_grade_change(self, db_conn, test_route):
        conn = db_conn
        route_id = test_route
        # YDS -> French conversion
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade="5.11a",
            old_system="yds",
            old_normalized="5.11a",
            new_grade="6c+",
            new_system="french",
            new_normalized="6c+",
            source_observation_id=None,
            change_reason="reconciliation: French majority",
            confidence=0.88,
        )

        history = get_route_history(conn, route_id, field="grade")
        assert len(history) == 1
        assert history[0]["old_system"] == "yds"
        assert history[0]["new_system"] == "french"
        assert history[0]["old_value"] == "5.11a"
        assert history[0]["new_value"] == "6c+"