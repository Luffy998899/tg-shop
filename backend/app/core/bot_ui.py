import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.entities import Setting


def default_bot_ui() -> dict:
    icons = get_settings().custom_emoji_ids
    buttons = [
        ("shop", "Shop — Browse & buy products", "Products", "shop:home", "🛍", "primary"),
        ("wallet", "Deposit — Add funds to your wallet", "Wallet", "wallet:funds", "👛", "primary"),
        ("profile", "My Profile", "Profile", "profile:home", "👤", "primary"),
        ("orders", "Purchase history", "History", "orders:list", "🧾", "primary"),
        ("referral", "Refer & Earn", "Refer & Earn", "referrals:home", "🎁", "success"),
        ("support", "Support — Get help", "Support", "menu:support", "💬", "primary"),
        ("api", "🤝 Reseller / API", "Reseller / API", "menu:api", "🤝", "primary"),
        ("warranty", "Warranty", "Warranty", "menu:warranty", "🛡", "primary"),
    ]
    return {
        "brand_name": "Nova Keys",
        "welcome_title": "🤑 Welcome to {brand}!",
        "greeting": "Hey {name}!",
        "intro": "We offer premium digital products at great prices. Fast, secure, and delivered straight to you.",
        "feature_lines": [
            "🛍 Shop — Browse and buy products",
            "⬇️ Deposit — Add funds to your wallet",
            "👤 My Profile — Balance and account",
            "💬 Support — Get help",
        ],
        "prompt": "Choose an option below to continue. 👇",
        "text_emojis": [
            {"emoji": "🤑", "emoji_id": "5373303394976929925"},
            {"emoji": "🛍", "emoji_id": "5373052667671093676"},
            {"emoji": "⬇️", "emoji_id": "6037157012242960559"},
            {"emoji": "👤", "emoji_id": "5373012449597335010"},
            {"emoji": "💬", "emoji_id": "5465300082628763143"},
            {"emoji": "👇", "emoji_id": "5355294670119263003"},
        ],
        "text_order": ["title", "greeting", "intro", "features", "prompt"],
        "text_style": "standard",
        "buttons_per_row": 2,
        "buttons": [
            {"id": key, "label": label, "quick_label": quick_label, "action": action, "emoji": emoji,
             "emoji_id": icons.get(key) or (icons.get("wallet", "") if key == "referral" else ""), "style": style, "enabled": True}
            for key, label, quick_label, action, emoji, style in buttons
        ],
        "quick_menu_enabled": True,
    }


async def load_bot_ui(session: AsyncSession) -> dict:
    defaults = default_bot_ui()
    setting = await session.scalar(select(Setting).where(Setting.key == "bot_ui"))
    if not setting:
        return defaults
    try:
        saved = json.loads(setting.value)
    except (TypeError, json.JSONDecodeError):
        return defaults
    if not isinstance(saved, dict):
        return defaults
    result = {**defaults, **saved}
    if not isinstance(result.get("buttons"), list):
        result["buttons"] = defaults["buttons"]
    if not isinstance(result.get("feature_lines"), list):
        result["feature_lines"] = defaults["feature_lines"]
    if not isinstance(result.get("text_order"), list):
        result["text_order"] = defaults["text_order"]
    if not isinstance(result.get("text_emojis"), list):
        result["text_emojis"] = defaults["text_emojis"]
    default_buttons = {item["id"]: item for item in defaults["buttons"]}
    merged_buttons = []
    for item in result["buttons"]:
        if not isinstance(item, dict):
            continue
        base = default_buttons.get(item.get("id"), {})
        merged_buttons.append({**base, **item,
                               "emoji_id": item.get("emoji_id") or base.get("emoji_id", ""),
                               "quick_label": item.get("quick_label") or base.get("quick_label") or item.get("label", "Menu")})
    existing_ids = {item.get("id") for item in merged_buttons}
    merged_buttons.extend(item for item in defaults["buttons"] if item["id"] not in existing_ids)
    if not any(item.get("action") == "referrals:home" for item in merged_buttons):
        merged_buttons.append(next(item for item in defaults["buttons"] if item["action"] == "referrals:home"))
    result["buttons"] = merged_buttons
    return result
