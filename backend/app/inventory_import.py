import argparse
import asyncio
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.entities import AuditLog, Product
from app.services.inventory import add_inventory_item


async def import_items(product_id: UUID, source: str) -> int:
    lines = [line for line in Path(source).read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        raise ValueError("input file has no inventory rows")
    async with SessionLocal() as session, session.begin():
        product = await session.scalar(select(Product).where(Product.id == product_id).with_for_update())
        if not product:
            raise ValueError("product does not exist")
        for value in lines:
            await add_inventory_item(session, product.id, value)
        session.add(AuditLog(action="inventory.import", entity_type="product", entity_id=str(product.id),
                             details={"items_added": len(lines)}))
    return len(lines)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Encrypt and import one sellable item per input line.")
    parser.add_argument("product_id", type=UUID)
    parser.add_argument("file", help="UTF-8 text file with one inventory item on each line")
    args = parser.parse_args()
    count = await import_items(args.product_id, args.file)
    logging.info("Imported %d inventory items", count)


if __name__ == "__main__":
    asyncio.run(main())
