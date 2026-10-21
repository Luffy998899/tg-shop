from functools import lru_cache
import json
from decimal import Decimal
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


_repo_env = Path(__file__).resolve().parents[3] / ".env"
_backend_env = Path(__file__).resolve().parents[2] / ".env"
_env_file = _repo_env if _repo_env.exists() else _backend_env


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(_env_file), extra="ignore", case_sensitive=False)

    app_env: str = "development"
    app_secret: str = ""
    inventory_encryption_key: str = ""
    database_url: str = "postgresql+asyncpg://nova:nova@postgres:5432/nova"
    redis_url: str = "redis://redis:6379/0"
    telegram_bot_token: str = ""
    bot_custom_emoji_ids: str = "{}"
    telegram_owner_id: int = 0
    required_channel_username: str = "@e_bundle_tools_Shopee"
    support_username: str = "nova_support"
    admin_web_url: str = "http://localhost:3000"
    admin_api_token: str = ""
    bsc_chain_id: int = 56
    bsc_rpc_urls: str = ""
    alchemy_bsc_rpc_url: str = ""
    alchemy_bsc_webhook_signing_key: str = ""
    alchemy_notify_auth_token: str = ""
    alchemy_bsc_webhook_id: str = ""
    bsc_deposit_mnemonic: str = ""
    bsc_sweep_enabled: bool = False
    bsc_sweep_min_usdt: Decimal = Decimal("10")
    bsc_sweep_gas_topup_bnb: Decimal = Decimal("0")
    bsc_sweep_gas_reserve_bnb: Decimal = Decimal("0.00005")
    bsc_sweep_confirmations: int = 12
    bsc_treasury_address: str = ""
    usdt_bep20_contract: str = ""
    usdt_bep20_receiver_address: str = ""
    bsc_confirmations: int = 12
    ltc_provider: str = "blockchair"
    ltc_rpc_url: str = ""
    ltc_rpc_user: str = ""
    ltc_rpc_password: str = ""
    ltc_xpub: str = ""
    ltc_confirmations: int = 6
    payment_poll_interval: int = 15
    payment_invoice_min_expiry: int = 3600
    payment_invoice_max_expiry: int = 7200
    low_stock_threshold: int = 3

    @property
    def bsc_endpoints(self) -> list[str]:
        return list(dict.fromkeys([
            *(value.strip() for value in self.bsc_rpc_urls.split(",") if value.strip()),
            "https://rpc-bnb.blockmachine.io",
            *([self.alchemy_bsc_rpc_url.strip()] if self.alchemy_bsc_rpc_url.strip() else []),
        ]))

    @property
    def custom_emoji_ids(self) -> dict[str, str]:
        try:
            values = json.loads(self.bot_custom_emoji_ids)
        except (TypeError, json.JSONDecodeError):
            return {}
        if not isinstance(values, dict):
            return {}
        return {str(key): str(value) for key, value in values.items()
                if str(value).isdigit()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
