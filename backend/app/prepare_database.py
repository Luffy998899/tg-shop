"""Railway pre-deploy: import once into an empty database, then apply migrations.

All old API/bot/worker instances must be stopped for the initial cutover.
Credentials and subprocess output are deliberately never printed.
"""
import asyncio
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.database import async_database_config

LOCK_ID = 726193513
MARKER = "_railway_import_complete"


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def postgres_environment(database_url: str) -> dict[str, str]:
    url = make_url(database_url)
    if url.drivername not in {"postgres", "postgresql", "postgresql+asyncpg"}:
        raise RuntimeError("Only PostgreSQL databases are supported.")
    env = os.environ.copy()
    # Use environment variables, never passwords in process arguments or logs.
    for key in list(env):
        if key.startswith("PG"):
            del env[key]
    env.update(PGHOST=url.host or "", PGPORT=str(url.port or 5432),
               PGUSER=url.username or "", PGPASSWORD=url.password or "",
               PGDATABASE=url.database or "postgres", PGCONNECT_TIMEOUT="15")
    for key, value in url.query.items():
        if key == "sslmode":
            env["PGSSLMODE"] = value
        elif key == "ssl":
            if value not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
                raise RuntimeError("Use a PostgreSQL sslmode in migration URLs.")
            env["PGSSLMODE"] = value
        elif key == "channel_binding":
            env["PGCHANNELBINDING"] = value
        else:
            raise RuntimeError("Unsupported migration URL parameter; use a standard PostgreSQL URL.")
    return env


async def run_tool(*args: str, env=None) -> None:
    process = await asyncio.create_subprocess_exec(
        *args, env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    # Drain stderr while the tool runs so a full pipe cannot block the restore.
    # Keep only a bounded tail; never print SQL, COPY contents, DETAIL or CONTEXT.
    tail = bytearray()
    while chunk := await process.stderr.read(4096):
        tail.extend(chunk)
        del tail[:-65536]
    if await process.wait():
        detail = tool_error_summary(bytes(tail), env or os.environ)
        raise RuntimeError(
            f"{Path(args[0]).name} failed: {detail} "
            "Import is not marked complete; services must stay stopped.")


def tool_error_summary(stderr: bytes, env) -> str:
    """Return one redacted primary error, excluding SQL and customer row details."""
    lines = stderr.decode("utf-8", errors="replace").splitlines()
    primary = next((line.strip() for line in lines
                    if re.match(r"^(?:pg_(?:dump|restore): error:|ERROR:|FATAL:)", line)), "")
    if not primary:
        return "No primary PostgreSQL error was provided."
    for key, value in env.items():
        if value and (key == "PGPASSWORD" or any(word in key.upper() for word in
                       ("SECRET", "TOKEN", "PASSWORD", "MNEMONIC", "KEY", "DATABASE_URL", "SOURCE_URL"))):
            primary = primary.replace(value, "[redacted]")
    primary = re.sub(r"\b[a-z][a-z0-9+.-]*://\S+", "[connection redacted]", primary, flags=re.I)
    primary = re.sub(r"'[^']*'", "'[value redacted]'", primary)
    primary = re.sub(r"(?i)\b(password|passfile)\s*=\s*\S+", r"\1=[redacted]", primary)
    return primary[:500]


def restore_contents_listing(listing: str) -> str:
    """Reuse the destination public schema without dropping or recreating it.

    Filter only the schema container's TOC entry. Tables, data, sequence values,
    constraints and all other entries remain subject to atomic restore.
    """
    return "".join(
        line for line in listing.splitlines(keepends=True)
        if not re.match(r"^\d+;\s+\d+\s+\d+\s+SCHEMA\s+-\s+public(?:\s|$)", line)
    )


def database_engine(url: str):
    normalized, connect_args = async_database_config(url)
    return create_async_engine(normalized, connect_args=connect_args, poolclass=NullPool)


async def public_objects(connection):
    rows = (await connection.execute(text(
        "SELECT c.relname, c.relkind FROM pg_class c "
        "JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='public' AND c.relkind IN ('r','p','S','v','m','f') "
        "ORDER BY c.relname"
    ))).all()
    # asyncpg returns PostgreSQL's internal "char" (relkind) as bytes.
    # Normalize before table/sequence comparisons and content verification.
    return [(name, kind.decode("ascii") if isinstance(kind, bytes) else kind)
            for name, kind in rows]


async def manifest(connection):
    await connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    await connection.execute(text("SET LOCAL extra_float_digits = 3"))
    result = {}
    for name, kind in await public_objects(connection):
        if name == MARKER:
            continue
        relation = f"public.{quote(name)}"
        if kind in {"r", "p"}:
            # Order-independent checksums cover every row without loading customer
            # data into Python or building an unbounded string on the DB server.
            row = (await connection.execute(text(
                "SELECT count(*), "
                "COALESCE(sum(('x'||substr(md5(row_to_json(t)::text),1,16))::bit(64)::bigint::numeric),0), "
                "COALESCE(sum(('x'||substr(md5(row_to_json(t)::text),17,16))::bit(64)::bigint::numeric),0) "
                f"FROM {relation} t"
            ))).one()
            result[(name, kind)] = tuple(row)
        elif kind == "S":
            result[(name, kind)] = tuple((await connection.execute(text(
                f"SELECT last_value, is_called FROM {relation}"
            ))).one())
        else:
            result[(name, kind)] = ()
    return result


async def import_once(target, source_url: str, target_url: str) -> None:
    if await target.scalar(text("SELECT to_regclass('public._railway_import_complete') IS NOT NULL")):
        print("Verified database import already completed; source will not be contacted.", flush=True)
        return
    if os.environ.get("DATABASE_IMPORT_WRITERS_STOPPED") != "yes":
        raise RuntimeError("Stop all old API, bot and worker services, then set DATABASE_IMPORT_WRITERS_STOPPED=yes.")
    if await public_objects(target):
        raise RuntimeError("Import refused: destination is not empty. Existing data will never be overwritten.")
    # Refuse even otherwise-empty databases with leftover enum types/functions.
    if await target.scalar(text(
        "SELECT EXISTS(SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace "
        "WHERE n.nspname='public') OR EXISTS(SELECT 1 FROM pg_proc p "
        "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public')"
    )):
        raise RuntimeError("Import requires a fresh destination public schema.")
    source_env = postgres_environment(source_url)
    target_env = postgres_environment(target_url)
    source_engine = database_engine(source_url)
    try:
        async with source_engine.connect() as source:
            source = await source.execution_options(isolation_level="REPEATABLE READ")
            async with source.begin():
                await source.execute(text("SET TRANSACTION READ ONLY"))
                if not await source.scalar(text("SELECT to_regclass('public.alembic_version') IS NOT NULL")):
                    raise RuntimeError("Source is missing the application migration history.")
                snapshot = await source.scalar(text("SELECT pg_export_snapshot()"))
                before = await manifest(source)
                required = {"users", "wallets", "orders", "inventory_items", "deposit_addresses"}
                if not required.issubset({name for name, kind in before if kind in {"r", "p"}}):
                    raise RuntimeError("Source is missing required shop tables; check the source connection.")
                with TemporaryDirectory(prefix="nova-db-import-") as directory:
                    archive = str(Path(directory) / "database.dump")
                    print("Copying application schema and data into Railway...", flush=True)
                    await run_tool("pg_dump", "--format=custom", "--schema=public", "--no-owner",
                                   "--no-privileges", f"--snapshot={snapshot}", f"--file={archive}", env=source_env)
                    listing_path = Path(directory) / "restore.list"
                    await run_tool("pg_restore", "--list", f"--file={listing_path}", archive,
                                   env=target_env)
                    listing_path.write_text(
                        restore_contents_listing(listing_path.read_text(encoding="utf-8")),
                        encoding="utf-8")
                    # A restore error rolls back all imported schema/data. Never --clean.
                    await run_tool("pg_restore", "--dbname=" + target_env["PGDATABASE"],
                                   "--single-transaction", "--exit-on-error", "--no-owner",
                                   "--no-privileges", "--no-tablespaces",
                                   f"--use-list={listing_path}", archive, env=target_env)
        # Catch accidental source writes during the cutover as well as copy errors.
        async with source_engine.begin() as latest_source:
            latest = await manifest(latest_source)
        if before != latest or before != await manifest(target):
            raise RuntimeError("Data verification failed or source changed. Keep services stopped; destination needs inspection.")
        await target.execute(text(
            f"CREATE TABLE public.{MARKER} (completed_at timestamptz NOT NULL DEFAULT now())"))
        await target.execute(text(f"INSERT INTO public.{MARKER} DEFAULT VALUES"))
        await target.commit()
        print("Import verified: table contents and sequence positions match.", flush=True)
    finally:
        await source_engine.dispose()


async def prepare() -> None:
    target_url = get_settings().database_url
    source_url = os.environ.get("DATABASE_IMPORT_SOURCE_URL", "").strip()
    engine = database_engine(target_url)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": LOCK_ID})
            await connection.commit()
            try:
                if source_url:
                    await import_once(connection, source_url, target_url)
                await connection.commit()
                await run_tool(sys.executable, "-m", "alembic", "upgrade", "head")
                print("Database ready.", flush=True)
            finally:
                await connection.rollback()
                await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_ID})
                await connection.commit()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(prepare())
    except Exception as error:
        # Database errors can contain credentials or SQL parameters.
        message = str(error) if type(error) is RuntimeError else type(error).__name__
        print(f"Database preparation stopped: {message}", file=sys.stderr)
        sys.exit(1)
