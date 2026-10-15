import html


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


def _product_notice(product, *, stock: int, added: int | None = None) -> str:
    """Build an announcement with per-product copy and automatically added facts."""
    name = f"{custom_emoji_markup(product.emoji, product.emoji_id)} {html.escape(str(product.name))}"
    description = html.escape(str(product.description or ""))
    price = html.escape(f"{product.price:.2f}")
    warranty = html.escape(format_warranty(product.warranty_days))
    if added is None:
        message = html.escape(str(getattr(product, "announcement_message", "") or "").strip())
        details = [f"🛡 Warranty: {warranty}", f"💵 Price: ${price}", f"📦 Stock: {stock}"]
    else:
        message = html.escape(str(getattr(product, "restock_message", "") or "").strip())
        details = [f"🛡 Warranty: {warranty}",
                   f"{custom_emoji_markup(product.restock_emoji, product.restock_emoji_id)} Added: {added}",
                   f"📦 Total available stock: {stock}", f"💵 Price: ${price}"]
    parts = [f"<b>{name}</b>"]
    if message:
        parts.append(message)
    if description:
        parts.append(description)
    parts.append("\n".join(details))
    return "\n\n".join(parts)


def custom_emoji_markup(fallback: str, custom_id: str = "") -> str:
    safe_fallback = html.escape(fallback or "✨")
    if custom_id and str(custom_id).isdigit():
        return f'<tg-emoji emoji-id="{custom_id}">{safe_fallback}</tg-emoji>'
    return safe_fallback


def stock_added_notice(product, added: int, available: int) -> str:
    """Build the customer-facing restock notice from committed stock counts."""
    return _product_notice(product, stock=available, added=added)


def product_added_notice(product, available: int) -> str:
    """Build the initial product announcement from its saved copy and product facts."""
    return _product_notice(product, stock=available)
