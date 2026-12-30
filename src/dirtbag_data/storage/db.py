"""Helpers de conexión a PostgreSQL/Supabase.

Supabase entrega las URLs con el esquema ``postgresql://`` (psycopg2 por
defecto en SQLAlchemy), pero el proyecto usa ``psycopg`` 3. Además, el
Transaction pooler (puerto 6543) de Supabase funciona en modo pgbouncer
transaction y no admite prepared statements de servidor: psycopg 3 debe
crearse con ``prepare_threshold=None``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url


def _is_supabase_host(host: str) -> bool:
    host = host.lower()
    return host.endswith(".supabase.co") or host.endswith(".supabase.com")


def normalize_database_url(url: str) -> str:
    """Normaliza una URL de Supabase/PostgreSQL para SQLAlchemy + psycopg 3.

    - ``postgres://`` / ``postgresql://`` -> ``postgresql+psycopg://``
    - Añade ``sslmode=require`` para hosts de Supabase si no viene indicado.
    """
    raw = url.strip()
    if not raw:
        return raw
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]
    if raw.startswith("postgresql://"):
        raw = "postgresql+psycopg://" + raw[len("postgresql://") :]

    parsed = make_url(raw)
    if _is_supabase_host(parsed.host or ""):
        query = dict(parsed.query)
        if "sslmode" not in query:
            query["sslmode"] = "require"
            return parsed.set(query=query).render_as_string(hide_password=False)
    return raw


def database_connect_args(url: str) -> dict[str, Any]:
    """Argumentos de conexión específicos del pooler de Supabase."""
    parsed = make_url(normalize_database_url(url))
    host = (parsed.host or "").lower()
    if parsed.port == 6543 or host.endswith(".pooler.supabase.com"):
        # Transaction pooler no soporta prepared statements de servidor.
        return {"prepare_threshold": None}
    return {}


def create_db_engine(url: str, **kwargs: Any) -> Engine:
    """Crea un engine SQLAlchemy compatible con local y Supabase."""
    normalized = normalize_database_url(url)
    user_connect_args = kwargs.pop("connect_args", {})
    connect_args = {**database_connect_args(normalized), **user_connect_args}
    kwargs.setdefault("pool_pre_ping", True)
    return create_engine(normalized, connect_args=connect_args, **kwargs)
