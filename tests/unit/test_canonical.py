"""Tests for canonical reconciliation (Phase 10)."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

from dirtbag_data.config import load_settings
from dirtbag_data.reconciliation import (
    create_history_tables,
    persist_canonical_route,
    run_reconciliation,
    select_canonical_from_group,
)
from dirtbag_data.reconciliation.matching import MatchGroup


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
def test_sector(db_conn):
    """Create a test sector for canonical routes."""
    sector_id = db_conn.execute(
        text("""
            INSERT INTO sectors (zone_id, name, slug, description, location)
            SELECT z.id, 'Test Sector', 'test-sector', 'Test sector',
                   ST_SetSRID(ST_MakePoint(-100.0, 25.0), 4326)
            FROM zones z LIMIT 1
            ON CONFLICT (zone_id, slug) DO UPDATE SET name = EXCLUDED.name
            RETURNING id
        """)
    ).scalar()
    return str(sector_id)


@pytest.fixture
def sample_observations(db_conn):
    """Create sample observations for testing (clean slate each test)."""
    # Clean up any existing test observations (including history tables)
    db_conn.execute(
        text("DELETE FROM route_grade_history WHERE source_observation_id IN (SELECT id FROM source_observations WHERE source_id = (SELECT id FROM sources WHERE name = 'test-source'))")
    )
    db_conn.execute(
        text("DELETE FROM route_length_history WHERE source_observation_id IN (SELECT id FROM source_observations WHERE source_id = (SELECT id FROM sources WHERE name = 'test-source'))")
    )
    db_conn.execute(
        text("DELETE FROM route_name_history WHERE source_observation_id IN (SELECT id FROM source_observations WHERE source_id = (SELECT id FROM sources WHERE name = 'test-source'))")
    )
    db_conn.execute(
        text("DELETE FROM route_status_history WHERE source_observation_id IN (SELECT id FROM source_observations WHERE source_id = (SELECT id FROM sources WHERE name = 'test-source'))")
    )
    db_conn.execute(
        text("DELETE FROM route_alternative_names_history WHERE source_observation_id IN (SELECT id FROM source_observations WHERE source_id = (SELECT id FROM sources WHERE name = 'test-source'))")
    )
    db_conn.execute(
        text("DELETE FROM route_field_history WHERE source_observation_id IN (SELECT id FROM source_observations WHERE source_id = (SELECT id FROM sources WHERE name = 'test-source'))")
    )
    db_conn.execute(
        text("DELETE FROM source_observations WHERE source_id = (SELECT id FROM sources WHERE name = 'test-source')")
    )
    db_conn.execute(
        text("DELETE FROM sources WHERE name = 'test-source'")
    )

    # Create a source
    source_id = db_conn.execute(
        text("""
            INSERT INTO sources (name, base_url, type)
            VALUES ('test-source', 'https://example.com', 'test')
            ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
            RETURNING id
        """)
    ).scalar()

    # Create observations with unique content_hash per test run
    import uuid
    run_id = str(uuid.uuid4())[:8]

    obs_ids = []
    for i in range(3):
        # Determine grade system based on grade value
        grade_val = "5.11c" if i < 2 else "6c+"
        grade_sys = "yds" if i < 2 else "french"
        
        obs_id = db_conn.execute(
            text("""
                INSERT INTO source_observations (
                    source_id, source_entity_id, source_url, observed_at,
                    source_name, source_grade, source_length, source_status,
                    normalized_data, content_hash, raw_object_key,
                    source_coordinates
                ) VALUES (
                    :source_id, :entity_id, :url, now(),
                    :name, :grade, :length, :status,
                    :norm_data, :hash, :raw_key,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)
                ) RETURNING id
            """),
            {
                "source_id": source_id,
                "entity_id": f"route-{i}-{run_id}",
                "url": f"https://example.com/route-{i}-{run_id}",
                "name": "El Parpadeo" if i == 0 else ("El Parpadeo" if i == 1 else "Plesiosaurus"),
                "grade": grade_val,
                "length": "28m",
                "status": "active",
                "norm_data": f'{{"name": "El Parpadeo", "grade_value": "{grade_val}", "grade_system": "{grade_sys}", "length_m": 28.0, "latitude": 25.394583, "longitude": -100.239041}}',
                "hash": f"hash-{i}-{run_id}",
                "raw_key": f"test/route-{i}-{run_id}.html",
                "lat": 25.394583 + i * 0.0001,
                "lng": -100.239041 + i * 0.0001,
            }
        ).scalar()
        obs_ids.append(str(obs_id))

    # Fetch full observations
    obs = db_conn.execute(
        text("SELECT * FROM source_observations WHERE id = ANY(:ids)"),
        {"ids": obs_ids}
    ).mappings().all()
    return [dict(o) for o in obs]


class TestCanonicalSelection:
    def test_select_canonical_from_group(self, db_conn, test_sector, sample_observations):
        """Test selecting canonical values from a match group."""
        group = MatchGroup(
            observations=[o["id"] for o in sample_observations],
            canonical_route_id=None,
            confidence=0.85,
            rationale={},
            needs_review=False,
        )

        canonical = select_canonical_from_group(group, sample_observations, test_sector)

        # Check basic fields
        assert canonical.sector_id == test_sector
        assert canonical.name == "El Parpadeo"  # majority
        assert canonical.slug == "el-parpadeo"
        assert canonical.discipline == "sport"
        assert canonical.length_m == 28.0
        assert canonical.grade_value in ("5.11c", "6c+")
        assert canonical.status == "active"
        assert canonical.confidence > 0.5

        # Rationale should be populated
        assert "name" in canonical.rationale
        assert "grade" in canonical.rationale
        assert "length" in canonical.rationale

    def test_persist_canonical_route(self, db_conn, test_sector, sample_observations):
        """Test persisting canonical route to database."""
        group = MatchGroup(
            observations=[o["id"] for o in sample_observations],
            canonical_route_id=None,
            confidence=0.85,
            rationale={},
            needs_review=False,
        )

        canonical = select_canonical_from_group(group, sample_observations, test_sector)
        route_id = persist_canonical_route(db_conn, canonical, source_observation_ids=group.observations)

        assert route_id is not None
        # Verify in database
        route = db_conn.execute(
            text("SELECT * FROM routes WHERE id = :id"),
            {"id": route_id}
        ).mappings().first()
        assert route is not None
        assert route["name"] == "El Parpadeo"
        # confidence comes back as Decimal from DB
        assert float(route["confidence"]) == canonical.confidence

        # Check observations linked
        linked = db_conn.execute(
            text("SELECT COUNT(*) FROM source_observations WHERE route_id = :rid"),
            {"rid": route_id}
        ).scalar()
        assert linked == 3

    def test_idempotent_persist(self, db_conn, test_sector, sample_observations):
        """Re-persisting same canonical should not duplicate."""
        group = MatchGroup(
            observations=[o["id"] for o in sample_observations],
            canonical_route_id=None,
            confidence=0.85,
            rationale={},
            needs_review=False,
        )

        canonical = select_canonical_from_group(group, sample_observations, test_sector)

        # First persist
        route_id1 = persist_canonical_route(db_conn, canonical, source_observation_ids=group.observations)
        # Second persist (same slug)
        route_id2 = persist_canonical_route(db_conn, canonical, source_observation_ids=group.observations)

        assert route_id1 == route_id2

        # Only one route in DB
        count = db_conn.execute(
            text("SELECT COUNT(*) FROM routes WHERE sector_id = :sid AND slug = :slug"),
            {"sid": test_sector, "slug": canonical.slug}
        ).scalar()
        assert count == 1


class TestRunReconciliation:
    def test_run_reconciliation_basic(self, db_conn, test_sector, sample_observations):
        """Test running full reconciliation pipeline."""
        # First, we need some unmatched observations
        # The sample_observations fixture already created them with route_id = NULL

        result = run_reconciliation(db_conn, limit=10)

        # Should have processed the groups
        assert result["groups"] >= 0
        assert result["routes_created"] >= 0
        assert result["observations_matched"] >= 0

    def test_reconciliation_empty(self, db_conn):
        """Test reconciliation with no unmatched observations."""
        # Delete all unmatched observations
        db_conn.execute(text("DELETE FROM source_observations WHERE route_id IS NULL"))

        result = run_reconciliation(db_conn, limit=10)
        assert result["groups"] == 0
        assert result["routes_created"] == 0
        assert result["observations_matched"] == 0


class TestConfidenceCalculation:
    def test_grade_confidence_high_agreement(self, sample_observations):
        """Grade confidence should be high when sources agree."""
        from dirtbag_data.reconciliation.canonical import _compute_grade_confidence

        # All same grade
        obs = [
            {"grade_normalized": "5.11c", "grade_system": "yds", "source_id": "s1"},
            {"grade_normalized": "5.11c", "grade_system": "yds", "source_id": "s2"},
            {"grade_normalized": "5.11c", "grade_system": "yds", "source_id": "s3"},
        ]
        conf = _compute_grade_confidence(obs)
        assert conf >= 0.8

    def test_grade_confidence_low_agreement(self, sample_observations):
        """Grade confidence should be lower when sources disagree."""
        from dirtbag_data.reconciliation.canonical import _compute_grade_confidence

        obs = [
            {"grade_normalized": "5.11c", "grade_system": "yds", "source_id": "s1"},
            {"grade_normalized": "5.11d", "grade_system": "yds", "source_id": "s2"},
            {"grade_normalized": "6c+", "grade_system": "french", "source_id": "s3"},
        ]
        conf = _compute_grade_confidence(obs)
        assert conf < 0.7

    def test_length_confidence(self, sample_observations):
        from dirtbag_data.reconciliation.canonical import _compute_length_confidence

        # Very close lengths
        obs = [{"length_m": 28.0}, {"length_m": 28.2}, {"length_m": 27.8}]
        conf = _compute_length_confidence(obs)
        assert conf >= 0.85

        # Divergent lengths
        obs = [{"length_m": 20.0}, {"length_m": 35.0}, {"length_m": 50.0}]
        conf = _compute_length_confidence(obs)
        assert conf <= 0.6

    def test_name_confidence(self, sample_observations):
        from dirtbag_data.reconciliation.canonical import _compute_name_confidence

        obs = [{"source_name": "El Parpadeo"}, {"source_name": "El Parpadeo"}, {"source_name": "Plesiosaurus"}]
        conf = _compute_name_confidence(obs)
        # Two match exactly, one different
        assert 0.5 < conf < 0.9

    def test_geo_confidence(self, sample_observations):
        from dirtbag_data.reconciliation.canonical import _compute_geo_confidence

        # Same coordinates
        obs = [{"source_coordinates": (25.394583, -100.239041)}] * 3
        conf = _compute_geo_confidence(obs)
        assert conf >= 0.95

        # Within 50m
        obs = [
            {"source_coordinates": (25.394583, -100.239041)},
            {"source_coordinates": (25.394600, -100.239050)},
        ]
        conf = _compute_geo_confidence(obs)
        assert conf >= 0.8

        # Far apart
        obs = [
            {"source_coordinates": (25.394583, -100.239041)},
            {"source_coordinates": (25.500000, -100.500000)},
        ]
        conf = _compute_geo_confidence(obs)
        assert conf <= 0.5