"""Change detection (spec §25): hash de contenido por observación.

Si ``old_hash == new_hash`` no hay cambio relevante → no se inserta nada
(idempotencia §28). Si difiere → nueva observación/version.

Se hashean SIEMPRE valores normalizados (no el texto crudo) para que un cambio
de formato (``5.11A`` vs ``5.11a``) no genere observaciones falsas.
"""

from __future__ import annotations

import hashlib
import json
import math


def content_hash(
    *,
    name: str,
    grade_value: str,
    grade_system: str,
    length_m: float | None,
    latitude: float | None,
    longitude: float | None,
    status: str,
) -> str:
    payload = {
        "name": " ".join(name.split()),
        "grade": f"{grade_system}:{grade_value}",
        "length_m": round(length_m, 1) if length_m is not None else None,
        "coordinates": (
            [round(latitude, 6), round(longitude, 6)]
            if latitude is not None and longitude is not None
            else None
        ),
        "status": status,
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def haversine_distance(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distance in meters between two WGS84 points (haversine formula)."""
    R = 6371000  # Earth radius in meters
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))
