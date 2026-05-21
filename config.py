from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "t", "yes", "y", "on"}


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    return default if raw is None or raw == "" else int(raw)


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    return default if raw is None or raw == "" else float(raw)


def _csv_int_env(name: str) -> set[int]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return set()
    return {int(item.strip()) for item in raw.split(",") if item.strip()}


@dataclass(frozen=True)
class Settings:
    safe_mode: bool
    kis_env: str
    kis_app_key: str
    kis_app_secret: str
    kis_account_no: str
    kis_account_product_code: str
    telegram_bot_token: str
    telegram_allowed_user_ids: set[int]
    daily_max_orders: int
    daily_max_loss_rate: float
    max_buy_amount_per_symbol: int
    market_open: str
    market_close: str
    db_path: Path

    @property
    def is_paper(self) -> bool:
        return self.kis_env == "paper"

    @property
    def can_place_real_orders(self) -> bool:
        return self.kis_env == "real" and not self.safe_mode


def load_settings() -> Settings:
    load_dotenv()
    kis_env = os.getenv("KIS_ENV", "paper").strip().lower()
    if kis_env not in {"paper", "real"}:
        raise ValueError("KIS_ENV must be either 'paper' or 'real'.")

    settings = Settings(
        safe_mode=_bool_env("SAFE_MODE", True),
        kis_env=kis_env,
        kis_app_key=os.getenv("KIS_APP_KEY", ""),
        kis_app_secret=os.getenv("KIS_APP_SECRET", ""),
        kis_account_no=os.getenv("KIS_ACCOUNT_NO", ""),
        kis_account_product_code=os.getenv("KIS_ACCOUNT_PRODUCT_CODE", "01"),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        telegram_allowed_user_ids=_csv_int_env("TELEGRAM_ALLOWED_USER_IDS"),
        daily_max_orders=_int_env("DAILY_MAX_ORDERS", 5),
        daily_max_loss_rate=_float_env("DAILY_MAX_LOSS_RATE", 0.03),
        max_buy_amount_per_symbol=_int_env("MAX_BUY_AMOUNT_PER_SYMBOL", 1_000_000),
        market_open=os.getenv("MARKET_OPEN", "09:00"),
        market_close=os.getenv("MARKET_CLOSE", "15:30"),
        db_path=Path(os.getenv("DB_PATH", "stock_bot.sqlite3")),
    )

    if settings.kis_env == "real" and settings.safe_mode:
        # Explicitly allowed. The app can query real account data but will not send orders.
        return settings
    if settings.kis_env == "real" and not settings.safe_mode:
        required = ["KIS_APP_KEY", "KIS_APP_SECRET", "KIS_ACCOUNT_NO", "TELEGRAM_BOT_TOKEN"]
    else:
        required = ["KIS_APP_KEY", "KIS_APP_SECRET", "KIS_ACCOUNT_NO", "TELEGRAM_BOT_TOKEN"]

    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")
    return settings
