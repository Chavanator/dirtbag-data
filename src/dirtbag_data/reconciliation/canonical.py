"""Canonical Reconciliation — Phase 10: transform match groups into canonical routes.

Pipeline:
1. For each MatchGroup, select canonical value per field
2. Compute overall confidence
3. Persist canonical route (upsert into routes table)
4. Link observations to canonical route
5. Record rationale per field
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import text
from sqlalchemy.engine import Connection

from dirtbag_data.normalization.grades import (
    GradeSystem,
    UnknownGradeError,
    convert,
    normalize_grade,
)
from dirtbag_data.reconciliation.history import (
    record_grade_change,
)
from dirtbag_data.reconciliation.matching import MatchGroup


def _parse_coords(val: Any) -> tuple[float, float] | None:
    """Parse coordinates from DB value (WKT string, tuple, or PostGIS object)."""
    if val is None:
        return None
    if isinstance(val, tuple) and len(val) == 2:
        return (float(val[0]), float(val[1]))
    if isinstance(val, str):
        # WKT: "POINT(lng lat)"
        m = re.match(r"POINT\s*\(\s*([-\d.]+)\s+([-\d.]+)\s*\)", val.strip(), re.IGNORECASE)
        if m:
            lng, lat = float(m.group(1)), float(m.group(2))
            return (lat, lng)
    # PostGIS geometry object with .x, .y
    if hasattr(val, 'x') and hasattr(val, 'y'):
        return (float(val.y), float(val.x))
    return None


@dataclass
class CanonicalRoute:
    """A canonical route ready for persistence."""
    # Identity
    sector_id: str
    name: str
    slug: str

    # Core attributes
    discipline: str
    is_multipitch: bool
    length_m: float | None
    grade_value: str | None
    grade_system: str | None
    grade_normalized: str | None
    status: str
    alternative_names: list[str]
    confidence: float

    # Metadata
    location: tuple[float, float] | None  # (lat, lng)
    description: str | None = None

    # Rationale per field
    rationale: dict[str, str] = field(default_factory=dict)


def _select_by_majority(values: list[Any], *, key: str | None = None) -> tuple[Any, str]:
    """Select most common value; return (value, rationale)."""
    if not values:
        return None, "no values"

    if key:
        # Extract attribute
        vals = [getattr(v, key) if hasattr(v, key) else v.get(key) for v in values]
    else:
        vals = list(values)

    # Filter None
    vals = [v for v in vals if v is not None]
    if not vals:
        return None, "all null"

    counter = Counter(vals)
    most_common, count = counter.most_common(1)[0]
    total = len(vals)

    if count > total / 2:
        rationale = f"majority ({count}/{total})"
    else:
        rationale = f"plurality ({count}/{total})"

    return most_common, rationale


def _select_most_recent(observations: list[dict], key: str) -> tuple[Any, str]:
    """Select value from most recent observation by observed_at."""
    if not observations:
        return None, "no observations"

    # Sort by observed_at descending
    sorted_obs = sorted(observations, key=lambda o: o.get("observed_at", ""), reverse=True)
    value = sorted_obs[0].get(key)
    rationale = f"most recent ({sorted_obs[0].get('observed_at', 'unknown')})"
    return value, rationale


def _compute_grade_confidence(observations: list[dict]) -> float:
    """Compute confidence for grade based on agreement across sources."""
    if not observations:
        return 0.0

    # Count normalized grades per system
    grade_counts = Counter()
    for obs in observations:
        g = obs.get("grade_normalized") or obs.get("source_grade")
        s = obs.get("grade_system")
        if g and s:
            grade_counts[(s, g)] += 1

    if not grade_counts:
        return 0.3

    total = sum(grade_counts.values())
    max_count = max(grade_counts.values())

    # Base confidence from agreement
    agreement = max_count / total

    # Bonus for multiple sources
    n_sources = len(set(obs.get("source_id") for obs in observations if obs.get("source_id")))
    source_bonus = min(n_sources * 0.05, 0.15)

    return min(agreement + source_bonus, 1.0)


def _compute_length_confidence(observations: list[dict]) -> float:
    """Compute confidence for length based on variance."""
    lengths = [obs.get("length_m") for obs in observations if obs.get("length_m") is not None]
    if not lengths:
        # Parse from source_length
        from dirtbag_data.normalization.lengths import parse_length
        for obs in observations:
            sl = obs.get("source_length")
            if sl:
                parsed = parse_length(sl)
                if parsed:
                    lengths.append(parsed)

    if not lengths:
        return 0.3
    if len(lengths) == 1:
        return 0.6

    # Coefficient of variation
    mean_len = sum(lengths) / len(lengths)
    if mean_len == 0:
        return 0.5

    variance = sum((length_val - mean_len) ** 2 for length_val in lengths) / len(lengths)
    cv = (variance ** 0.5) / mean_len

    # Low CV = high confidence
    if cv < 0.05:
        return 0.95
    elif cv < 0.10:
        return 0.85
    elif cv < 0.20:
        return 0.7
    else:
        return 0.5


def _compute_name_confidence(observations: list[dict]) -> float:
    """Compute confidence for name based on string similarity."""
    names = [obs.get("source_name") for obs in observations if obs.get("source_name")]
    if not names:
        return 0.3
    if len(names) == 1:
        return 0.7

    # Average pairwise similarity
    total_sim = 0
    pairs = 0
    for i, n1 in enumerate(names):
        for n2 in names[i+1:]:
            total_sim += fuzz.token_set_ratio(n1, n2) / 100.0
            pairs += 1

    return total_sim / pairs if pairs > 0 else 0.5


def _compute_geo_confidence(observations: list[dict]) -> float:
    """Compute confidence based on geographic clustering."""
    parsed_coords = [_parse_coords(obs.get("source_coordinates")) for obs in observations]
    coords = [c for c in parsed_coords if c is not None]
    if not coords:
        return 0.3
    if len(coords) == 1:
        return 0.7

    # Check if all within 50m
    from dirtbag_data.pipeline.change_detection import haversine_distance
    max_dist = 0
    for i, c1 in enumerate(coords):
        for c2 in coords[i+1:]:
            d = haversine_distance(c1[0], c1[1], c2[0], c2[1])
            max_dist = max(max_dist, d)

    if max_dist <= 50:
        return 0.95
    elif max_dist <= 200:
        return 0.8
    elif max_dist <= 500:
        return 0.6
    else:
        return 0.4


def select_canonical_from_group(
    group: MatchGroup,
    observations: list[dict],
    sector_id: str,
) -> CanonicalRoute:
    """Select canonical values for all fields from a match group.

    Args:
        group: MatchGroup with observation IDs
        observations: Full observation dicts (from DB)
        sector_id: Sector UUID for the canonical route

    Returns:
        CanonicalRoute ready for persistence
    """
    # Filter observations for this group
    group_obs = [o for o in observations if o["id"] in group.observations]
    if not group_obs:
        raise ValueError("No observations in group")

    # Helper to get field values from observations
    def get_vals(key):
        return [o.get(key) for o in group_obs if o.get(key) is not None]

    # --- NAME ---
    names = get_vals("source_name")
    canonical_name, name_rationale = _select_by_majority(names)
    if not canonical_name:
        canonical_name, name_rationale = _select_most_recent(group_obs, "source_name")
    name_conf = _compute_name_confidence(group_obs)

    # --- GRADE ---
    # Try to find consensus grade across systems
    grade_candidates = []
    for obs in group_obs:
        g = obs.get("source_grade")
        # grade_system may be in column or in normalized_data JSONB
        s = obs.get("grade_system") or obs.get("normalized_data", {}).get("grade_system")
        if g and s:
            try:
                norm = normalize_grade(g, GradeSystem(s))
                grade_candidates.append((norm.normalized, norm.system))
            except UnknownGradeError:
                pass

    if grade_candidates:
        # Majority on (system, normalized)
        grade_counter = Counter(grade_candidates)
        (canon_grade, canon_system), count = grade_counter.most_common(1)[0]
        grade_rationale = f"majority system+grade ({count}/{len(grade_candidates)})"
        # Try to also provide French normalized if different
        canon_normalized = canon_grade
        if canon_system != GradeSystem.FRENCH:
            try:
                conv = convert(canon_grade, canon_system, GradeSystem.FRENCH)
                if conv:
                    canon_normalized = conv.normalized
            except Exception:
                pass
        grade_conf = _compute_grade_confidence(group_obs)
    else:
        canon_grade = canon_system = canon_normalized = None
        grade_rationale = "no grade data"
        grade_conf = 0.0

    # --- LENGTH ---
    # Try length_m first, then parse from source_length
    lengths = get_vals("length_m")
    if not lengths:
        # Parse from source_length strings like "28m", "90ft"
        from dirtbag_data.normalization.lengths import parse_length
        for obs in group_obs:
            sl = obs.get("source_length")
            if sl:
                parsed = parse_length(sl)
                if parsed:
                    lengths.append(parsed)

    if lengths:
        # Median for robustness
        sorted_lengths = sorted(lengths)
        mid = len(sorted_lengths) // 2
        canonical_length = (sorted_lengths[mid] + sorted_lengths[~mid]) / 2
        length_rationale = f"median of {len(lengths)} values"
    else:
        canonical_length = None
        length_rationale = "no length data"
    length_conf = _compute_length_confidence(group_obs)

    # --- DISCIPLINE ---
    disciplines = get_vals("discipline")
    canonical_discipline, disc_rationale = _select_by_majority(disciplines)
    if not canonical_discipline:
        canonical_discipline = "sport"  # default

    # --- MULTIPITCH ---
    multipitch_vals = [o.get("is_multipitch", False) for o in group_obs if o.get("is_multipitch") is not None]
    canonical_multipitch = any(multipitch_vals) if multipitch_vals else False

    # --- STATUS ---
    statuses = get_vals("source_status") or ["active"]
    # Prefer "closed"/"removed" over "active" if any source reports it
    priority = {"removed": 3, "closed": 2, "active": 1, "unknown": 0}
    canonical_status = max(statuses, key=lambda s: priority.get(s, 0))
    status_rationale = f"max priority among {len(statuses)} sources"

    # --- ALTERNATIVE NAMES ---
    all_names = set()
    for obs in group_obs:
        if obs.get("source_name"):
            all_names.add(obs["source_name"])
        for alt in obs.get("normalized_data", {}).get("alternative_names", []):
            all_names.add(alt)
    all_names.discard(canonical_name)
    alternative_names = sorted(all_names)

    # --- LOCATION ---
    parsed_coords = [_parse_coords(o.get("source_coordinates")) for o in group_obs]
    coords = [c for c in parsed_coords if c is not None]
    if coords:
        # Average coordinates
        avg_lat = sum(c[0] for c in coords) / len(coords)
        avg_lng = sum(c[1] for c in coords) / len(coords)
        location = (avg_lat, avg_lng)
    else:
        location = None

    # --- SLUG ---
    import re
    slug = re.sub(r"[^a-z0-9]+", "-", canonical_name.lower()).strip("-")[:80]

    # --- OVERALL CONFIDENCE ---
    # Weighted average of field confidences
    confidences = {
        "name": name_conf * 0.25,
        "grade": grade_conf * 0.30,
        "length": length_conf * 0.15,
        "status": 0.9 * 0.10,
        "discipline": 0.8 * 0.10,
        "geo": _compute_geo_confidence(group_obs) * 0.10,
    }
    overall_confidence = sum(confidences.values())

    # Rationale dict
    rationale = {
        "name": name_rationale,
        "grade": grade_rationale,
        "length": length_rationale,
        "status": status_rationale,
        "discipline": disc_rationale,
        "confidence_breakdown": confidences,
    }

    return CanonicalRoute(
        sector_id=sector_id,
        name=canonical_name,
        slug=slug,
        discipline=canonical_discipline,
        is_multipitch=canonical_multipitch,
        length_m=canonical_length,
        grade_value=canon_grade,
        grade_system=canon_system.value if canon_system else None,
        grade_normalized=canon_normalized,
        status=canonical_status,
        alternative_names=alternative_names,
        confidence=round(overall_confidence, 3),
        location=location,
        rationale=rationale,
    )


def persist_canonical_route(
    conn: Connection,
    canonical: CanonicalRoute,
    *,
    source_observation_ids: list[str] | None = None,
) -> str:
    """Upsert canonical route into routes table and link observations.

    Returns:
        route_id (UUID)
    """

    # Upsert route
    route_id = conn.execute(
        text("""
            INSERT INTO routes (
                sector_id, name, slug, discipline, is_multipitch,
                length_m, grade_value, grade_system, grade_normalized,
                status, alternative_names, confidence, location,
                created_at, updated_at
            ) VALUES (
                :sector_id, :name, :slug, :discipline, :is_multipitch,
                :length_m, :grade_value, :grade_system, :grade_normalized,
                :status, :alternative_names, :confidence,
                ST_SetSRID(ST_MakePoint(:lng, :lat), 4326),
                now(), now()
            )
            ON CONFLICT (sector_id, slug) DO UPDATE SET
                name = EXCLUDED.name,
                discipline = EXCLUDED.discipline,
                is_multipitch = EXCLUDED.is_multipitch,
                length_m = EXCLUDED.length_m,
                grade_value = EXCLUDED.grade_value,
                grade_system = EXCLUDED.grade_system,
                grade_normalized = EXCLUDED.grade_normalized,
                status = EXCLUDED.status,
                alternative_names = EXCLUDED.alternative_names,
                confidence = EXCLUDED.confidence,
                location = EXCLUDED.location,
                updated_at = now()
            RETURNING id
        """),
        {
            "sector_id": canonical.sector_id,
            "name": canonical.name,
            "slug": canonical.slug,
            "discipline": canonical.discipline,
            "is_multipitch": canonical.is_multipitch,
            "length_m": canonical.length_m,
            "grade_value": canonical.grade_value,
            "grade_system": canonical.grade_system,
            "grade_normalized": canonical.grade_normalized,
            "status": canonical.status,
            "alternative_names": canonical.alternative_names,
            "confidence": canonical.confidence,
            "lat": canonical.location[0] if canonical.location else None,
            "lng": canonical.location[1] if canonical.location else None,
        }
    ).scalar_one()

    # Record history for each field if route already existed (check updated_at vs created_at)
    # For now, we record all changes as they happen during reconciliation

    # Link observations to canonical route
    if source_observation_ids:
        for obs_id in source_observation_ids:
            conn.execute(
                text("""
                    UPDATE source_observations
                    SET route_id = :route_id
                    WHERE id = :obs_id AND route_id IS NULL
                """),
                {"route_id": route_id, "obs_id": obs_id}
            )

    return str(route_id)


def reconcile_group(
    conn: Connection,
    group: MatchGroup,
    observations: list[dict],
    sector_id: str,
) -> str:
    """Full reconciliation for one match group: select canonical → persist → link.

    Returns:
        route_id of created/updated canonical route
    """
    canonical = select_canonical_from_group(group, observations, sector_id)
    route_id = persist_canonical_route(conn, canonical, source_observation_ids=group.observations)

    # Record history for each field (if this is an update, not insert)
    # We'd need to check if route existed before; for now record all
    if canonical.grade_value:
        record_grade_change(
            conn,
            route_id=route_id,
            old_grade=None,  # Would need to fetch existing
            old_system=None,
            old_normalized=None,
            new_grade=canonical.grade_value,
            new_system=canonical.grade_system,
            new_normalized=canonical.grade_normalized,
            source_observation_id=group.observations[0] if group.observations else None,
            change_reason=canonical.rationale.get("grade", "reconciliation"),
            confidence=canonical.confidence,
        )

    return route_id


def run_reconciliation(
    conn: Connection,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Run full reconciliation pipeline.

    Steps:
    1. Get all unmatched observations (route_id IS NULL)
    2. Cluster them into match groups
    3. For each group, select canonical values and persist
    4. Return summary stats
    """
    from dirtbag_data.reconciliation import cluster_observations

    # 1. Get unmatched observations
    query = "SELECT * FROM source_observations WHERE route_id IS NULL"
    if limit:
        query += f" LIMIT {limit}"

    obs_rows = conn.execute(text(query)).mappings().all()
    observations = [dict(r) for r in obs_rows]

    if not observations:
        return {"groups": 0, "routes_created": 0, "observations_matched": 0}

    # 2. Cluster into groups
    obs_ids = [str(o["id"]) for o in observations]
    groups = cluster_observations(conn, obs_ids)

    # 3. Reconcile each group
    routes_created = 0
    obs_matched = 0

    for group in groups:
        if not group.observations:
            continue

        # Find sector for this group (from first observation's area_path or sector)
        # For now, use a default sector - in production this would come from geo match
        sector_id = None
        for obs in observations:
            if obs["id"] in group.observations:
                # Try to find sector from area_path or coordinates
                pass

        if not sector_id:
            # Fallback: use first sector in DB
            sector_id = conn.execute(
                text("SELECT id FROM sectors LIMIT 1")
            ).scalar()
            if not sector_id:
                continue

        try:
            reconcile_group(conn, group, observations, sector_id)
            routes_created += 1
            obs_matched += len(group.observations)
        except Exception as e:
            print(f"Error reconciling group {group}: {e}")
            continue

    return {
        "groups": len(groups),
        "routes_created": routes_created,
        "observations_matched": obs_matched,
        "observations_remaining": len(observations) - obs_matched,
    }