"""Check the configured database without displaying its connection string."""

import asyncio

from sqlalchemy import text

from app.core.db import engine


async def main() -> None:
    try:
        async with engine.connect() as connection:
            database, version = (await connection.execute(
                text("SELECT current_database(), current_setting('server_version')")
            )).one()
        print(f"Database connection OK: {database} (PostgreSQL {version})")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
