from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from zoneinfo import ZoneInfo

from config import Settings
from database import Database, PendingOrder


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reason: str


class RiskManager:
    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db
        self.tz = ZoneInfo("Asia/Seoul")

    def validate_order_request(
        self, user_id: int, side: str, symbol: str, quantity: int, order_type: str, price: int
    ) -> RiskDecision:
        if side not in {"buy", "sell"}:
            return RiskDecision(False, "주문 방향은 buy 또는 sell이어야 합니다.")
        if not symbol.isdigit() or len(symbol) != 6:
            return RiskDecision(False, "종목코드는 6자리 숫자여야 합니다.")
        if quantity <= 0:
            return RiskDecision(False, "수량은 1주 이상이어야 합니다.")
        if order_type not in {"market", "limit"}:
            return RiskDecision(False, "주문 유형은 market 또는 limit만 가능합니다.")
        if order_type == "limit" and price <= 0:
            return RiskDecision(False, "지정가 주문은 가격이 필요합니다.")
        if self.db.count_orders_today(user_id) >= self.settings.daily_max_orders:
            return RiskDecision(False, "하루 최대 주문 횟수에 도달했습니다.")
        if side == "buy":
            basis_price = price if order_type == "limit" else 0
            if basis_price > 0 and basis_price * quantity > self.settings.max_buy_amount_per_symbol:
                return RiskDecision(False, "종목당 최대 매수금을 초과했습니다.")
        return RiskDecision(True, "OK")

    def validate_before_execution(self, user_id: int, order: PendingOrder, estimated_price: int | None = None) -> RiskDecision:
        if not self.is_market_open():
            return RiskDecision(False, "장 운영시간이 아닙니다.")
        if self.db.count_orders_today(user_id) >= self.settings.daily_max_orders:
            return RiskDecision(False, "하루 최대 주문 횟수에 도달했습니다.")
        if order.side == "buy":
            basis_price = order.price or estimated_price or 0
            if basis_price > 0 and basis_price * order.quantity > self.settings.max_buy_amount_per_symbol:
                return RiskDecision(False, "종목당 최대 매수금을 초과했습니다.")
        return RiskDecision(True, "OK")

    def is_market_open(self) -> bool:
        now = datetime.now(self.tz)
        if now.weekday() >= 5:
            return False
        open_time = self._parse_time(self.settings.market_open)
        close_time = self._parse_time(self.settings.market_close)
        return open_time <= now.time() <= close_time

    def daily_loss_status(self) -> str:
        return (
            f"일일 최대 손실률 제한: {self.settings.daily_max_loss_rate:.2%}\n"
            "주문 실행 전 당일 최초 평가금액과 현재 평가금액을 비교합니다."
        )

    def validate_daily_loss(self, user_id: int, current_equity: int) -> RiskDecision:
        if current_equity <= 0:
            return RiskDecision(False, "현재 평가금액을 확인할 수 없어 일일 손실 검사를 통과할 수 없습니다.")
        trade_date = datetime.now(self.tz).date().isoformat()
        opening_equity = self.db.get_or_create_opening_equity(user_id, trade_date, current_equity)
        if opening_equity <= 0:
            return RiskDecision(False, "당일 기준 평가금액이 올바르지 않습니다.")
        loss_rate = (opening_equity - current_equity) / opening_equity
        if loss_rate >= self.settings.daily_max_loss_rate:
            return RiskDecision(
                False,
                f"일일 최대 손실률 초과: 현재 {loss_rate:.2%}, 제한 {self.settings.daily_max_loss_rate:.2%}",
            )
        return RiskDecision(True, f"현재 일일 손실률: {max(loss_rate, 0):.2%}")

    @staticmethod
    def _parse_time(value: str) -> time:
        hour, minute = value.split(":", 1)
        return time(hour=int(hour), minute=int(minute))
