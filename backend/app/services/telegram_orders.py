from datetime import datetime
from html import escape
from decimal import Decimal


def delivered_order_message(
    *, code: str, product_name: str, quantity: int, amount: Decimal,
    created_at: datetime, delivered_content: str, instructions: str = "",
) -> str:
    """Format an automatic or manual delivery as a readable Telegram HTML receipt."""
    date = created_at.strftime("%b %d, %Y %H:%M")
    codes = [line.strip() for line in delivered_content.splitlines() if line.strip()]
    if not codes:
        codes = [delivered_content.strip()]
    code_lines = "\n".join(f"{index}. <code>{escape(item)}</code>" for index, item in enumerate(codes, 1))
    quantity_label = f"Your {quantity} codes:" if quantity > 1 else "Your code:"
    receipt = (
        f"<b>Order {escape(code)}</b>\n\n"
        f"🤖 {escape(product_name)}\n"
        f"Quantity: {quantity}\n"
        f"Amount: ${amount:.2f}\n"
        "Status: ✅ Delivered\n"
        f"Date: {escape(date)}\n\n"
        f"<b>{quantity_label}</b>\n{code_lines}"
    )
    if instructions.strip():
        receipt += (
            "\n\n<b>How To Redeem</b>\n"
            "<i>Follow these steps carefully:</i>\n"
            f"<blockquote>{escape(instructions.strip())}</blockquote>"
        )
    return receipt
