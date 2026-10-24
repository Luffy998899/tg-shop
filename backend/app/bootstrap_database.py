"""Initialize the current application schema on a verified-empty PostgreSQL database.

The legacy 0001 Alembic revision calls create_all() with current metadata, after
which later historical revisions try to re-add columns. For a blank target,
initialize the current schema and keep Alembic stamped at the current revision.
"""
import asyncio

from sqlalchemy import inspect, text

from app.core.db import engine
from app.models.entities import Base


def _public_objects(connection) -> tuple[list[str], list[str]]:
    inspector = inspect(connection)
    return (inspector.get_table_names(schema="public"),
            inspector.get_sequence_names(schema="public"))


async def initialize() -> None:
    async with engine.begin() as connection:
        tables, sequences = await connection.run_sync(_public_objects)
        # `alembic stamp head` creates this marker even when schema setup failed.
        # It is safe to preserve it when it is the only public table; stamping
        # must never be mistaken for creation of the application schema.
        unexpected_tables = set(tables) - {"alembic_version"}
        if unexpected_tables or sequences:
            raise RuntimeError(
                "Refusing to initialize: Supabase public schema contains application objects. "
                "Do not drop objects or retry blindly; inspect the database first."
            )

        await connection.run_sync(Base.metadata.create_all)
        # This sequence is migration-managed rather than declared in the ORM
        # models. Index zero is reserved for the treasury; customer addresses
        # start at one when the database is empty.
        await connection.execute(text(
            "CREATE SEQUENCE public.bsc_deposit_address_index_seq START WITH 0 MINVALUE 0"
        ))
        await connection.execute(text(
            "SELECT setval('public.bsc_deposit_address_index_seq', "
            "GREATEST(COALESCE((SELECT MAX(derivation_index) + 1 FROM public.deposit_addresses), 1), 1), "
            "false)"
        ))
    print("Current application tables initialized in the empty public schema.")
    print("Alembic is already stamped; verify the tables before importing data.")


async def main() -> None:
    try:
        await initialize()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
