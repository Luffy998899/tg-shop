import html
import json
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Setting


DEFAULT_PRODUCT_NOTICE_TEMPLATES = {
    "product": (
        "🆕 <b>{product_name}</b>\n"
        "🛡 Warranty: {warranty}\n"
        "💵 Price: ${price}\n"
        "📦 Stock: {stock}"
    ),
    "restock": (
        "📦 <b>{product_name}</b>\n"
        "🛡 Warranty: {warranty}\n\n"
        "✅ Added: {added}\n"
        "📦 Total available stock: {stock}\n"
        "💵 Price: ${price}"
    ),
}
TEMPLATE_KEY = "product_notice_templates"
_PLACEHOLDER = re.compile(r"\{(product_name|added|stock|warranty|price)\}")


def format_warranty(days: int) -> str:
    if days <= 0:
        return "No warranty"
    years = round(days / 365)
    if years and abs(days - years * 365) <= 15:
        return f"{years} year" + ("s" if years != 1 else "")
    months = round(days / 30)
    if months and abs(days - months * 30) <= 2:
        return f"{months} month" + ("s" if months != 1 else "")
    return f"{days} day" + ("s" if days != 1 else "")


async def load_product_notice_templates(session: AsyncSession) -> dict[str, str]:
    setting = await session.scalar(select(Setting).where(Setting.key == TEMPLATE_KEY))
    try:
        saved = json.loads(setting.value) if setting else {}
    except (TypeError, json.JSONDecodeError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    return {
        kind: saved.get(kind) if isinstance(saved.get(kind), str) else default
        for kind, default in DEFAULT_PRODUCT_NOTICE_TEMPLATES.items()
    }


def render_product_notice(template: str, product, *, stock: int, added: int | None = None) -> str:
    values = {
        "product_name": html.escape(str(product.name)),
        "added": html.escape(str(added if added is not None else stock)),
        "stock": html.escape(str(stock)),
        "warranty": html.escape(format_warranty(product.warranty_days)),
        "price": html.escape(f"{product.price:.2f}"),
    }
    return _PLACEHOLDER.sub(lambda match: values[match.group(1)], template)


def stock_added_notice(product, added: int, available: int, template: str | None = None) -> str:
    """Build the customer-facing restock notice from committed stock counts."""
    return render_product_notice(
        template or DEFAULT_PRODUCT_NOTICE_TEMPLATES["restock"], product,
        stock=available, added=added,
    )


def product_added_notice(product, available: int, template: str | None = None) -> str:
    """Build the initial product announcement using the saved product layout."""
    return render_product_notice(
        template or DEFAULT_PRODUCT_NOTICE_TEMPLATES["product"], product,
        stock=available,
    )
