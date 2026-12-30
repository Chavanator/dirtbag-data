"""Entity Resolution — Phase 6: matching source observations to canonical routes.

Pipeline:
1. Candidate Generation — find potential matches for each observation
2. Scoring — RapidFuzz (name) + PostGIS (geo) + grade/length comparison
3. Clustering — group observations that likely represent the same route
4. Review Queue — flag ambiguous matches for manual resolution
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import text
from sqlalchemy.engine import Connection


@dataclass
class MatchCandidate:
    """A potential match between an observation and a canonical route (or another obs)."""
    observation_id: str
    target_id: str           # route_id or another observation_id
    target_type: str         # "route" | "observation"
    score: float             # 0.0 - 1.0
    reasons: list[str] = field(default_factory=list)


@dataclass
class MatchGroup:
    """A cluster of observations that likely represent the same canonical route."""
    observations: list[str]  # observation IDs
    canonical_route_id: str | None = None
    confidence: float = 0.0
    rationale: dict[str, str] = field(default_factory=dict)
    needs_review: bool = False


# Scoring weights (spec §21)
WEIGHT_NAME = 0.40
WEIGHT_GEO = 0.30
WEIGHT_GRADE = 0.20
WEIGHT_LENGTH = 0.10

# Thresholds
AUTO_MERGE_THRESHOLD = 0.85    # ≥ 0.85 → auto-merge
REVIEW_THRESHOLD = 0.60        # 0.60 - 0.85 → manual review
REJECT_THRESHOLD = 0.60        # < 0.60 → no match

GEO_DISTANCE_THRESHOLD_M = 50  # meters


def normalize_name(name: str) -> str:
    """Normalize route name for comparison (spec §21.1)."""
    import re
    # Lowercase, remove accents, remove non-alphanumeric except spaces
    name = name.lower().strip()
    # Remove common prefixes/suffixes
    name = re.sub(r'^(la|el|los|las)\s+', '', name)
    name = re.sub(r'\s+(directo|directa|variante|var\.?)$', '', name)
    # Collapse whitespace
    name = re.sub(r'\s+', ' ', name)
    return name


def name_similarity(name1: str, name2: str) -> float:
    """RapidFuzz token set ratio (handles reordering, partial matches)."""
    n1 = normalize_name(name1)
    n2 = normalize_name(name2)
    if not n1 or not n2:
        return 0.0
    return fuzz.token_set_ratio(n1, n2) / 100.0


def grade_match(grade1: str | None, system1: str | None,
                grade2: str | None, system2: str | None) -> float:
    """Compare grades — 1.0 if same normalized grade, 0.5 if convertible, 0.0 otherwise."""
    if not grade1 or not grade2:
        return 0.5  # unknown → neutral

    # Same system → exact match on normalized
    if system1 and system2 and system1 == system2:
        return 1.0 if grade1 == grade2 else 0.0

    # Different systems → try conversion via equivalence tables
    from dirtbag_data.normalization.grades import (
        GradeSystem,
        UnknownGradeError,
        convert,
        normalize_grade,
    )
    try:
        g1 = normalize_grade(grade1, GradeSystem(system1) if system1 else None)
        g2 = normalize_grade(grade2, GradeSystem(system2) if system2 else None)
        conv = convert(g1.normalized, g1.system, g2.system)
        if conv and conv.normalized == g2.normalized:
            return 1.0
        # Check reverse
        conv2 = convert(g2.normalized, g2.system, g1.system)
        if conv2 and conv2.normalized == g1.normalized:
            return 1.0
    except (UnknownGradeError, ValueError):
        pass
    return 0.0


def length_match(length1: float | None, length2: float | None) -> float:
    """±10% tolerance → 1.0, ±25% → 0.5, else 0.0."""
    if length1 is None or length2 is None:
        return 0.5
    if length1 == 0 or length2 == 0:
        return 0.5
    ratio = min(length1, length2) / max(length1, length2)
    if ratio >= 0.9:
        return 1.0
    if ratio >= 0.75:
        return 0.5
    return 0.0


def _parse_wkt_point(wkt: str) -> tuple[float, float] | None:
    """Parse 'POINT(lng lat)' -> (lat, lng)."""
    import re
    m = re.match(r"POINT\s*\(\s*([-\d.]+)\s+([-\d.]+)\s*\)", wkt.strip(), re.IGNORECASE)
    if m:
        lng, lat = float(m.group(1)), float(m.group(2))
        return (lat, lng)
    return None


def score_candidate(obs: dict[str, Any], target: dict[str, Any]) -> MatchCandidate:
    """Score a single observation-target pair."""
    reasons = []

    # Name similarity (40%)
    name_score = name_similarity(obs.get("source_name", ""), target.get("source_name", "") or target.get("name", ""))
    reasons.append(f"name={name_score:.2f}")

    # Geographic distance (30%)
    geo_score = 0.0
    obs_coords = obs.get("source_coordinates")
    target_coords = target.get("source_coordinates")
    if target_coords is None:
        # Try WKT location from routes table
        loc = target.get("location")
        if loc:
            target_coords = _parse_wkt_point(loc)

    if obs_coords and target_coords:
        # Both are (lat, lng) tuples
        from dirtbag_data.pipeline.change_detection import haversine_distance
        try:
            dist = haversine_distance(
                obs_coords[0], obs_coords[1],
                target_coords[0], target_coords[1]
            )
            if dist <= GEO_DISTANCE_THRESHOLD_M:
                geo_score = 1.0
            elif dist <= 200:
                geo_score = 0.7
            elif dist <= 500:
                geo_score = 0.4
            else:
                geo_score = 0.0
            reasons.append(f"geo={dist:.0f}m")
        except Exception:
            geo_score = 0.0
            reasons.append("geo=error")

    # Grade match (20%)
    grade_score = grade_match(
        obs.get("source_grade"), obs.get("grade_system"),
        target.get("source_grade") or target.get("grade_value"),
        target.get("grade_system")
    )
    reasons.append(f"grade={grade_score:.2f}")

    # Length match (10%)
    length_score = length_match(
        obs.get("length_m"),
        target.get("length_m")
    )
    reasons.append(f"length={length_score:.2f}")

    # Weighted total
    total = (
        WEIGHT_NAME * name_score +
        WEIGHT_GEO * geo_score +
        WEIGHT_GRADE * grade_score +
        WEIGHT_LENGTH * length_score
    )

    return MatchCandidate(
        observation_id=obs["id"],
        target_id=target["id"],
        target_type=target.get("type", "observation"),
        score=round(total, 3),
        reasons=reasons,
    )


def find_candidates_for_observation(
    conn: Connection,
    obs_id: str,
    *,
    limit: int = 20,
) -> list[MatchCandidate]:
    """Generate match candidates for a single observation.

    Searches:
    1. Existing canonical routes in same sector/zone
    2. Other unmatched observations in same sector/zone
    """
    # Get the observation
    obs_row = conn.execute(
        text("""
            SELECT so.*, s.name as source_name
            FROM source_observations so
            JOIN sources s ON s.id = so.source_id
            WHERE so.id = :obs_id
        """),
        {"obs_id": obs_id}
    ).mappings().first()

    if not obs_row:
        return []

    obs = dict(obs_row)

    def _coords_from_row(row, key: str) -> tuple[float, float] | None:
        """Extract (lat, lng) from row[key] — handles WKT string or tuple."""
        val = row.get(key)
        if val is None:
            return None
        if isinstance(val, tuple):
            return val  # already (lat, lng)
        if isinstance(val, str):
            return _parse_wkt_point(val)
        # Could be a PostGIS geometry object with .x, .y
        if hasattr(val, 'x') and hasattr(val, 'y'):
            return (float(val.y), float(val.x))
        return None

    obs_coords = _coords_from_row(obs, "source_coordinates")

    # Build search query: same sector (via route_id) OR same zone (via geo)
    # For now, search all observations in same zone (by proximity)
    candidates = []

    # 1. Try exact sector match via already-linked routes
    if obs_row["route_id"]:
        sector_routes = conn.execute(
            text("""
                SELECT r.id, r.name, r.grade_value, r.grade_system, r.length_m,
                       r.location, 'route' as type
                FROM routes r
                WHERE r.sector_id = (
                    SELECT sector_id FROM routes WHERE id = :route_id
                )
            """),
            {"route_id": str(obs_row["route_id"])}
        ).mappings().all()
        for r in sector_routes:
            candidates.append(score_candidate(obs, dict(r)))

    # 2. Geographic proximity: all routes within 500m
    if obs_coords:
        lat, lng = obs_coords
        nearby_routes = conn.execute(
            text("""
                SELECT r.id, r.name, r.grade_value, r.grade_system, r.length_m,
                       r.location, 'route' as type
                FROM routes r
                WHERE ST_DWithin(
                    r.location,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                    500
                )
                LIMIT :limit
            """),
            {"lat": lat, "lng": lng, "limit": limit}
        ).mappings().all()
        for r in nearby_routes:
            candidates.append(score_candidate(obs, dict(r)))

    # 3. Other unmatched observations in same zone
    if obs_coords:
        lat, lng = obs_coords
        nearby_obs = conn.execute(
            text("""
                SELECT so.id, so.source_name, so.source_grade, so.source_length,
                       so.normalized_data, so.source_coordinates, 'observation' as type
                FROM source_observations so
                WHERE so.id != :obs_id
                  AND so.route_id IS NULL
                  AND ST_DWithin(
                      so.source_coordinates,
                      ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                      500
                  )
                LIMIT :limit
            """),
            {"obs_id": obs_id, "lat": lat, "lng": lng, "limit": limit}
        ).mappings().all()
        for o in nearby_obs:
            candidates.append(score_candidate(obs, dict(o)))

    # Sort by score descending
    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates[:limit]


def cluster_observations(
    conn: Connection,
    observation_ids: list[str],
    *,
    auto_merge_threshold: float = AUTO_MERGE_THRESHOLD,
) -> list[MatchGroup]:
    """Cluster observations into match groups using greedy agglomerative clustering."""
    # Get all observations
    if not observation_ids:
        return []

    placeholders = ",".join([f":id{i}" for i in range(len(observation_ids))])
    params = {f"id{i}": oid for i, oid in enumerate(observation_ids)}

    obs_rows = conn.execute(
        text(f"""
            SELECT so.*, s.name as source_name
            FROM source_observations so
            JOIN sources s ON s.id = so.source_id
            WHERE so.id IN ({placeholders})
        """),
        params
    ).mappings().all()

    observations = [dict(r) for r in obs_rows]

    # Build similarity matrix
    n = len(observations)
    groups: list[MatchGroup] = []
    assigned = [False] * n

    for i in range(n):
        if assigned[i]:
            continue

        # Start new group with observation i
        group_obs = [observations[i]["id"]]
        assigned[i] = True

        # Find all other observations that match this one above threshold
        for j in range(i + 1, n):
            if assigned[j]:
                continue
            cand = score_candidate(observations[i], observations[j])
            if cand.score >= auto_merge_threshold:
                group_obs.append(observations[j]["id"])
                assigned[j] = True

        # Create group
        groups.append(MatchGroup(
            observations=group_obs,
            canonical_route_id=None,
            confidence=min(auto_merge_threshold, 0.9),  # will be refined in reconciliation
            rationale={},
            needs_review=False,
        ))

    return groups


def get_review_queue(
    conn: Connection,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Get observation pairs that need manual review (score in review range)."""
    # Find all unmatched observations
    unmatched = conn.execute(
        text("""
            SELECT so.id, so.source_name, so.source_grade, so.source_length,
                   so.source_coordinates, so.normalized_data,
                   s.name as source_name
            FROM source_observations so
            JOIN sources s ON s.id = so.source_id
            WHERE so.route_id IS NULL
            ORDER BY so.observed_at DESC
            LIMIT :limit
        """),
        {"limit": limit * 2}
    ).mappings().all()

    review_items = []
    for i, obs1 in enumerate(unmatched):
        for obs2 in unmatched[i+1:]:
            cand = score_candidate(dict(obs1), dict(obs2))
            if REVIEW_THRESHOLD <= cand.score < AUTO_MERGE_THRESHOLD:
                review_items.append({
                    "observation_a": dict(obs1),
                    "observation_b": dict(obs2),
                    "score": cand.score,
                    "reasons": cand.reasons,
                })

    review_items.sort(key=lambda x: x["score"], reverse=True)
    return review_items[:limit]