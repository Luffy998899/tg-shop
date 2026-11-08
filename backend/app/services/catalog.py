import html
import re


def render_product_text(value: str) -> str:
    """Escape user text and translate :numeric_id: into Telegram custom emoji."""
    return re.sub(r":([0-9]{1,32}):",
                  lambda match: custom_emoji_markup("✨", match.group(1)),
                  html.escape(str(value or "")))


def button_emoji_parts(text: str, emoji_id: str | None = None,
                       fallback_emoji: str = "") -> dict:
    """Buttons support a single custom icon, separately from plain label text."""
    match = re.search(r":([0-9]{1,32}):", text)
    if match:
        emoji_id = match.group(1)
        text = text[:match.start()] + text[match.end():]
        text = re.sub(r":[0-9]{1,32}:", "✨", text).strip()
    if emoji_id and re.fullmatch(r"[0-9]{1,32}", str(emoji_id)):
        return {"text": text, "icon_custom_emoji_id": str(emoji_id)}
    return {"text": f"{fallback_emoji} {text}".strip()}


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
    description = render_product_text(product.description or "")
    price = html.escape(f"{product.price:.2f}")
    warranty = html.escape(format_warranty(product.warranty_days))
    if added is None:
        template = str(getattr(product, "announcement_message", "") or "").strip()
        values = {"stock": str(stock), "warranty": format_warranty(product.warranty_days), "price": f"${product.price:.2f}"}
        message = render_product_text(re.sub(r"\{(stock|warranty|price)\}", lambda match: values[match.group(1)], template))
        # Saved announcement copy is the complete announcement. Appending the
        # auto-generated facts made edited copy look stale and duplicated details.
        if message:
            return f"<b>{name}</b>\n\n{message}"
        details = [f"🛡 Warranty: {warranty}", f"💵 Price: ${price}", f"📦 Stock: {stock}"]
    else:
        template = str(getattr(product, "restock_message", "") or "").strip()
        if template:
            values = {"added": str(added), "stock": str(stock),
                      "warranty": format_warranty(product.warranty_days),
                      "price": f"${product.price:.2f}"}
            text = re.sub(r"\{(added|stock|warranty|price)\}",
                          lambda match: values[match.group(1)], template)
            return render_product_text(text)
        message = ""
        details = [f"{custom_emoji_markup(product.restock_emoji, product.restock_emoji_id)} Added: {added}",
                   f"➡️ Warranty: {warranty}",
                   f"➡️ Current stock: {stock}", f"➡️ Price: ${price}"]
    parts = [f"<b>{name}</b>"]
    if message:
        parts.append(message)
    if description and added is None:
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
