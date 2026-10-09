"""Helpers for PostgreSQL URLs used by the async SQLAlchemy stack."""

from sqlalchemy.engine import make_url


def async_database_config(database_url: str) -> tuple[str, dict[str, object]]:
    """Normalize provider URLs for SQLAlchemy's asyncpg dialect.

    Neon provides standard libpq URLs (including ``sslmode`` and
    ``channel_binding`` query parameters). asyncpg uses ``ssl`` instead of
    libpq's ``sslmode`` and doesn't need the channel-binding parameter.
    """
    url = make_url(database_url.strip())
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+asyncpg")
    elif url.drivername != "postgresql+asyncpg":
        raise ValueError("DATABASE_URL must use PostgreSQL (postgresql:// or postgresql+asyncpg://)")

    query = dict(url.query)
    sslmode = query.pop("sslmode", None)
    query.pop("channel_binding", None)
    explicit_ssl = query.pop("ssl", None)
    url = url.set(query=query)

    connect_args: dict[str, object] = {"timeout": 10}
    ssl = explicit_ssl or sslmode
    if ssl is None and url.host and url.host.endswith(".neon.tech"):
        ssl = "require"
    if ssl is not None:
        connect_args["ssl"] = ssl

    return url.render_as_string(hide_password=False), connect_args
