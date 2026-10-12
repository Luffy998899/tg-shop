import html
import json
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Setting


DEFAULT_PRODUCT_NOTICE_TEMPLATES = {
    "product": (
        "<b>{product_emoji} {product_name}</b>\n"
        "🛡 Warranty: {warranty}\n"
        "💵 Price: ${price}\n"
        "📦 Stock: {stock}"
    ),
    "restock": (
        "<b>{product_emoji} {product_name}</b>\n"
        "🛡 Warranty: {warranty}\n\n"
        "{restock_emoji} Added: {added}\n"
        "📦 Total available stock: {stock}\n"
        "💵 Price: ${price}"
    ),
}
TEMPLATE_KEY = "product_notice_templates"
_PLACEHOLDER = re.compile(r"\{(product_name|product_emoji|restock_emoji|added|stock|warranty|price)\}")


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
        "product_emoji": custom_emoji_markup(product.emoji, product.emoji_id),
        "restock_emoji": custom_emoji_markup(product.restock_emoji, product.restock_emoji_id),
        "added": html.escape(str(added if added is not None else stock)),
        "stock": html.escape(str(stock)),
        "warranty": html.escape(format_warranty(product.warranty_days)),
        "price": html.escape(f"{product.price:.2f}"),
    }
    rendered = _PLACEHOLDER.sub(lambda match: values[match.group(1)], template)
    if "{product_emoji}" not in template:
        rendered = f"{values['product_emoji']} {rendered}"
    if added is not None and "{restock_emoji}" not in template:
        if "Added:" in rendered:
            rendered = rendered.replace("Added:", f"{values['restock_emoji']} Added:", 1)
        else:
            rendered = f"{values['restock_emoji']} {rendered}"
    return rendered


def custom_emoji_markup(fallback: str, custom_id: str = "") -> str:
    safe_fallback = html.escape(fallback or "✨")
    if custom_id and str(custom_id).isdigit():
        return f'<tg-emoji emoji-id="{custom_id}">{safe_fallback}</tg-emoji>'
    return safe_fallback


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
