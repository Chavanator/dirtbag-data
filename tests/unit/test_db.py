"""Tests de normalización de URLs y opciones del pooler de Supabase."""

from sqlalchemy.engine import make_url

from dirtbag_data.storage.db import database_connect_args, normalize_database_url


def test_normalizes_supabase_pooler_url():
    raw = (
        "postgresql://postgres.abc:p%40ss@aws-2-us-east-1.pooler.supabase.com:6543/postgres"
    )
    normalized = normalize_database_url(raw)
    parsed = make_url(normalized)
    assert parsed.drivername == "postgresql+psycopg"
    assert parsed.password == "p@ss"
    assert parsed.port == 6543
    assert parsed.query["sslmode"] == "require"


def test_local_url_is_untouched():
    raw = "postgresql+psycopg://dirtbag:dirtbag@localhost:5433/dirtbag"
    assert normalize_database_url(raw) == raw
    assert database_connect_args(raw) == {}


def test_pooler_disables_server_prepared_statements():
    url = "postgresql+psycopg://user:pass@aws-2-us-east-1.pooler.supabase.com:6543/postgres"
    assert database_connect_args(url) == {"prepare_threshold": None}
