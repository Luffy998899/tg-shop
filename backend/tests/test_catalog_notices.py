from types import SimpleNamespace

from app.services.catalog import button_emoji_parts, product_added_notice, render_product_text, stock_added_notice


def test_button_uses_configured_custom_icon_without_duplicate_fallback():
    assert button_emoji_parts("Shop", "6131856574353776928", "🛍") == {
        "text": "Shop", "icon_custom_emoji_id": "6131856574353776928"}
    assert button_emoji_parts("Shop", None, "🛍") == {"text": "🛍 Shop"}


def test_button_shortcode_overrides_default_and_stays_plain_text():
    result = button_emoji_parts(":6131856574353776928: Buy :4956721670690702265:", "123", "🛍")
    assert result == {"text": "Buy ✨", "icon_custom_emoji_id": "6131856574353776928"}


def product(**changes):
    values = dict(name="Product", emoji="✨", emoji_id="", description="Description",
                  price=10, warranty_days=0, restock_emoji="✅", restock_emoji_id="",
                  restock_message="", announcement_message="")
    return SimpleNamespace(**(values | changes))


def test_restock_template_replaces_whole_message_and_expands_values():
    template = (":6131856574353776928: CHATGPT PLUS\n\n"
                ":4956721670690702265: Added: {added}\n"
                ":6301041417816901358: Warranty: {warranty}\n"
                ":6301041417816901358: Current stock: {stock}\n"
                ":6301041417816901358: Price: {price}")
    result = stock_added_notice(product(restock_message=template), 2, 3)
    assert result.startswith('<tg-emoji emoji-id="6131856574353776928">✨</tg-emoji> CHATGPT PLUS')
    assert "Added: 2" in result
    assert "Warranty: No warranty" in result
    assert "Current stock: 3" in result
    assert "Price: $10.00" in result
    assert "Description" not in result
    assert "<b>" not in result
    assert "{" not in result


def test_description_emoji_rendering_escapes_html_and_keeps_placeholders_literal():
    text = '<b>Text & :6301041417816901358:</b> {stock}'
    result = render_product_text(text)
    assert '&lt;b&gt;Text &amp; <tg-emoji emoji-id="6301041417816901358">✨</tg-emoji>&lt;/b&gt; {stock}' == result
    assert result in product_added_notice(product(description=text), 2)


def test_blank_restock_uses_default_and_unknown_placeholders_are_literal():
    result = stock_added_notice(product(restock_message="  "), 2, 3)
    assert "✅ Added: 2" in result
    assert "Current stock: 3" in result
    assert "Price: $10.00" in result
    assert stock_added_notice(product(restock_message="{unknown} <script>"), 2, 3) == "{unknown} &lt;script&gt;"
