from __future__ import annotations

import asyncio
import logging

from config import load_settings
from database import Database
from kis_api import KISClient
from risk_manager import RiskManager
from strategy import Strategy
from telegram_bot import TelegramStockBot


def build_bot() -> TelegramStockBot:
    settings = load_settings()
    db = Database(settings.db_path)
    kis = KISClient(settings)
    risk = RiskManager(settings, db)
    strategy = Strategy(db)
    return TelegramStockBot(settings, db, kis, risk, strategy)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    bot = build_bot()
    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
