import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import routes


@pytest.mark.asyncio
async def test_admin_auth_requires_configured_bearer_token(monkeypatch):
    class Settings:
        admin_api_token = "secret-token"

    monkeypatch.setattr(routes, "get_settings", lambda: Settings())
    await routes.require_admin_token("Bearer secret-token")
    with pytest.raises(HTTPException) as error:
        await routes.require_admin_token("Bearer wrong-token")
    assert error.value.status_code == 401


def test_sensitive_order_and_wallet_admin_routes_are_registered():
    assert any(route.path == "/api/v1/admin/products/{product_id}" and "DELETE" in route.methods
               for route in routes.router.routes)
    assert any(route.path == "/api/v1/admin/categories/{category_id}" and "DELETE" in route.methods
               for route in routes.router.routes)
    routes_by_path = {route.path: route.methods for route in routes.router.routes}
    assert "GET" in routes_by_path["/api/v1/admin/orders"]
    assert "GET" in routes_by_path["/api/v1/admin/orders/{order_id}"]
    assert "POST" in routes_by_path["/api/v1/admin/orders/{order_id}/deliver"]
    assert "POST" in routes_by_path["/api/v1/admin/customers/{customer_id}/wallet-adjust"]
    assert "POST" in routes_by_path["/api/v1/admin/deposit-sweeps"]
    assert "/api/v1/admin/deposit-addresses/{deposit_address_id}/sweep" not in routes_by_path


def test_wallet_adjustments_require_a_nonzero_amount_and_reason():
    with pytest.raises(ValidationError):
        routes.WalletAdjustment(amount=0, reason="Manual correction")
    with pytest.raises(ValidationError):
        routes.WalletAdjustment(amount=5, reason=" ")
    payload = routes.WalletAdjustment(amount="5.00", reason="Support correction")
    assert str(payload.amount) == "5.00"


def test_delivery_content_cannot_be_blank():
    with pytest.raises(ValidationError):
        routes.DeliveryWrite(content="  ")
    assert routes.DeliveryWrite(content="  item code  ").content == "item code"
