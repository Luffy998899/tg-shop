from sqlalchemy.engine import make_url

from app.core.database import async_database_config


def test_neon_libpq_url_becomes_asyncpg_with_tls():
    url, connect_args = async_database_config(
        "postgresql://nova:p%40ss@ep-example-pooler.us-east-2.aws.neon.tech/nova"
        "?sslmode=require&channel_binding=require"
    )

    parsed = make_url(url)
    assert parsed.drivername == "postgresql+asyncpg"
    assert parsed.password == "p@ss"
    assert parsed.host == "ep-example-pooler.us-east-2.aws.neon.tech"
    assert "sslmode" not in parsed.query
    assert "channel_binding" not in parsed.query
    assert connect_args == {"timeout": 10, "prepared_statement_cache_size": 0, "statement_cache_size": 0, "ssl": "require"}


def test_neon_url_enforces_tls_without_ssl_query():
    _, connect_args = async_database_config(
        "postgresql://nova:secret@ep-example.neon.tech/nova"
    )

    assert connect_args == {"timeout": 10, "prepared_statement_cache_size": 0, "statement_cache_size": 0, "ssl": "require"}


def test_local_asyncpg_url_does_not_enable_ssl():
    url, connect_args = async_database_config(
        "postgresql+asyncpg://nova:nova@postgres:5432/nova"
    )

    assert make_url(url).drivername == "postgresql+asyncpg"
    assert connect_args == {"timeout": 10, "prepared_statement_cache_size": 0, "statement_cache_size": 0}
