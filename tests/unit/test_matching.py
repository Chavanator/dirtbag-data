"""Tests for entity resolution / matching (Phase 6)."""

from __future__ import annotations

from dirtbag_data.reconciliation.matching import (
    grade_match,
    length_match,
    name_similarity,
    normalize_name,
    score_candidate,
)


class TestNameNormalization:
    def test_basic_normalization(self):
        # normalize_name removes Spanish articles (el, la, los, las)
        assert normalize_name("El Parpadeo") == "parpadeo"
        assert normalize_name("  EL  PARPADEO  ") == "parpadeo"
        assert normalize_name("La Vía") == "vía"

    def test_prefix_removal(self):
        # Spanish articles
        assert normalize_name("El Parpadeo") == "parpadeo"
        assert normalize_name("La Vía") == "vía"
        assert normalize_name("Los Delirios") == "delirios"
        assert normalize_name("Las Ánimas") == "ánimas"

    def test_suffix_removal(self):
        assert normalize_name("Vía Directo") == "vía"
        assert normalize_name("Ruta Variante") == "ruta"
        assert normalize_name("El Parpadeo Var.") == "parpadeo"


class TestNameSimilarity:
    def test_exact_match(self):
        assert name_similarity("El Parpadeo", "El Parpadeo") == 1.0
        assert name_similarity("parpadeo", "parpadeo") == 1.0

    def test_typo_tolerance(self):
        # "Pleciosaurus" vs "Plesiosaurus" (spec example)
        score = name_similarity("Pleciosaurus", "Plesiosaurus")
        assert score > 0.8  # Should be high

    def test_reordering(self):
        # Token set ratio handles reordering
        score = name_similarity("Vía del Sol", "Sol del Vía")
        assert score > 0.7

    def test_partial_match(self):
        score = name_similarity("El Parpadeo Directo", "El Parpadeo")
        assert score > 0.7

    def test_different_names(self):
        score = name_similarity("El Parpadeo", "Luz del Río")
        assert score < 0.5


class TestGradeMatch:
    def test_same_system_exact(self):
        assert grade_match("6c+", "french", "6c+", "french") == 1.0
        assert grade_match("5.11a", "yds", "5.11a", "yds") == 1.0

    def test_same_system_different(self):
        assert grade_match("6c+", "french", "6c", "french") == 0.0

    def test_cross_system_conversion(self):
        # 5.11a (YDS) ≈ 7b (French) per equivalence table
        score = grade_match("5.11a", "yds", "7b", "french")
        assert score == 1.0

        # 5.11c (YDS) ≈ 7c (French)
        score = grade_match("5.11c", "yds", "7c", "french")
        assert score == 1.0

        # V4 (V-scale) ≈ 6b (Font) per equivalence table
        score = grade_match("V4", "v_scale", "6b", "font")
        assert score == 1.0

    def test_unknown_grade(self):
        assert grade_match(None, "french", "6c+", "french") == 0.5
        assert grade_match("6c+", "french", None, "french") == 0.5
        assert grade_match(None, None, None, None) == 0.5


class TestLengthMatch:
    def test_exact(self):
        assert length_match(27.4, 27.4) == 1.0

    def test_within_10_percent(self):
        assert length_match(27.0, 27.4) == 1.0  # ~1.5%
        assert length_match(25.0, 27.4) == 1.0  # ~8.7%

    def test_within_25_percent(self):
        assert length_match(22.0, 27.4) == 0.5  # ~19.7%
        assert length_match(34.0, 27.4) == 0.5  # ~24.1%

    def test_outside_tolerance(self):
        assert length_match(20.0, 27.4) == 0.0  # ~27%
        assert length_match(10.0, 27.4) == 0.0

    def test_none_handling(self):
        assert length_match(None, 27.4) == 0.5
        assert length_match(27.4, None) == 0.5
        assert length_match(None, None) == 0.5


class TestScoreCandidate:
    def test_perfect_match(self):
        obs = {
            "id": "obs1",
            "source_name": "El Parpadeo",
            "source_grade": "5.11c",
            "grade_system": "yds",
            "length_m": 28.0,
            "source_coordinates": (25.394583, -100.239041),
        }
        target = {
            "id": "route1",
            "name": "El Parpadeo",
            "grade_value": "5.11c",
            "grade_system": "yds",
            "length_m": 28.0,
            "location": "POINT(-100.239041 25.394583)",
            "type": "route",
        }
        cand = score_candidate(obs, target)
        assert cand.score >= 0.95
        assert cand.target_type == "route"

    def test_name_only_difference(self):
        obs = {
            "id": "obs1",
            "source_name": "El Parpadeo",
            "source_grade": "5.11c",
            "grade_system": "yds",
            "length_m": 28.0,
            "source_coordinates": (25.394583, -100.239041),
        }
        target = {
            "id": "route1",
            "name": "Luz del Río",  # Different name
            "grade_value": "5.11c",
            "grade_system": "yds",
            "length_m": 28.0,
            "location": "POINT(-100.239041 25.394583)",
            "type": "route",
        }
        cand = score_candidate(obs, target)
        # Name similarity ~0.32, but perfect geo/grade/length
        # 0.4*0.32 + 0.3*1.0 + 0.2*1.0 + 0.1*1.0 = 0.728
        assert 0.7 < cand.score < 0.8

    def test_geo_proximity_boost(self):
        obs = {
            "id": "obs1",
            "source_name": "Alien Tufa",
            "source_grade": "5.11c",
            "grade_system": "yds",
            "length_m": 28.0,
            "source_coordinates": (25.394583, -100.239041),
        }
        target = {
            "id": "route1",
            "name": "Luz del Río",  # Different name, low similarity
            "grade_value": "5.11c",
            "grade_system": "yds",
            "length_m": 28.0,
            "location": "POINT(-100.239041 25.394583)",  # Same coords
            "type": "route",
        }
        cand = score_candidate(obs, target)
        # Name similarity low (~0.3), but geo=1.0, grade=1.0, length=1.0
        # 0.4*0.3 + 0.3*1.0 + 0.2*1.0 + 0.1*1.0 = 0.72
        assert 0.65 < cand.score < 0.8