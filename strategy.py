from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from database import Database


STRATEGY_NAME = "ma_cross_strategy"
STRATEGY_COMMAND_NAME = "ma_cross"


@dataclass(frozen=True)
class MarketBar:
    date: str
    close: int
    volume: int


@dataclass(frozen=True)
class StrategySignal:
    signal: str
    strength: str
    reason: str
    price: int
    ma5: float
    ma20: float
    avg_volume5: float
    volume: int

    @property
    def is_trade_signal(self) -> bool:
        return self.signal in {"buy", "sell"}

    def to_payload(self) -> dict[str, Any]:
        return {
            "signal": self.signal,
            "strength": self.strength,
            "reason": self.reason,
            "price": self.price,
            "ma5": self.ma5,
            "ma20": self.ma20,
            "avg_volume5": self.avg_volume5,
            "volume": self.volume,
        }


@dataclass(frozen=True)
class BacktestResult:
    trades: int
    wins: int
    losses: int
    total_return: float
    last_equity: float


class Strategy:
    def __init__(self, db: Database) -> None:
        self.db = db

    def set_stop_take(self, user_id: int, stop_loss_rate: float | None, take_profit_rate: float | None) -> None:
        self.db.set_risk_settings(user_id, stop_loss_rate, take_profit_rate)

    def describe(self, user_id: int) -> str:
        risk = self.db.get_risk_settings(user_id)
        stop = "not set" if risk["stop_loss_rate"] is None else f"{risk['stop_loss_rate']:.2%}"
        take = "not set" if risk["take_profit_rate"] is None else f"{risk['take_profit_rate']:.2%}"
        enabled = self.db.is_strategy_enabled(user_id, STRATEGY_NAME)
        return f"ma_cross_strategy: {'ON' if enabled else 'OFF'}\nstop loss: {stop}\ntake profit: {take}"

    def set_ma_cross_enabled(self, user_id: int, enabled: bool) -> None:
        self.db.set_strategy_enabled(user_id, STRATEGY_NAME, enabled)

    def is_ma_cross_enabled(self, user_id: int) -> bool:
        return self.db.is_strategy_enabled(user_id, STRATEGY_NAME)

    def require_candidate(self, user_id: int, symbol: str) -> dict[str, Any]:
        candidate = self.db.get_candidate(user_id, symbol)
        if candidate is None:
            raise ValueError(f"{symbol}은 선정된 후보 종목이 아닙니다. 먼저 /scan 을 실행하세요.")
        return candidate

    def evaluate_ma_cross(self, rows: list[dict[str, Any]], buy_price: int | None = None) -> StrategySignal:
        bars = self._parse_bars(rows)
        if len(bars) < 21:
            raise ValueError("At least 21 daily bars are required.")

        closes = [bar.close for bar in bars]
        volumes = [bar.volume for bar in bars]
        prev_ma5 = self._avg(closes[-6:-1])
        prev_ma20 = self._avg(closes[-21:-1])
        ma5 = self._avg(closes[-5:])
        ma20 = self._avg(closes[-20:])
        price = closes[-1]
        volume = volumes[-1]
        avg_volume5 = self._avg(volumes[-6:-1])

        golden_cross = prev_ma5 <= prev_ma20 and ma5 > ma20 and price > ma20
        dead_cross = prev_ma5 >= prev_ma20 and ma5 < ma20
        strong_volume = volume > avg_volume5

        if buy_price and buy_price > 0:
            pnl_rate = (price - buy_price) / buy_price
            if pnl_rate <= -0.03:
                return StrategySignal("sell", "risk", "손절: 매수가 대비 3% 이상 하락", price, ma5, ma20, avg_volume5, volume)
            if pnl_rate >= 0.06:
                return StrategySignal("sell", "risk", "익절: 매수가 대비 6% 이상 상승", price, ma5, ma20, avg_volume5, volume)

        if golden_cross:
            strength = "strong" if strong_volume else "normal"
            reason = "5일선이 20일선을 상향 돌파했고 현재가가 20일선 위에 있습니다"
            if strong_volume:
                reason += "; 거래량이 최근 5일 평균보다 큽니다"
            return StrategySignal("buy", strength, reason, price, ma5, ma20, avg_volume5, volume)
        if dead_cross:
            return StrategySignal("sell", "normal", "5일선이 20일선을 하향 이탈했습니다", price, ma5, ma20, avg_volume5, volume)
        return StrategySignal("hold", "none", "이동평균 교차 신호가 없습니다", price, ma5, ma20, avg_volume5, volume)

    def backtest_ma_cross(self, rows: list[dict[str, Any]], initial_cash: int = 1_000_000) -> BacktestResult:
        bars = self._parse_bars(rows)
        if len(bars) < 30:
            raise ValueError("At least 30 daily bars are required for backtest.")

        cash = float(initial_cash)
        qty = 0
        buy_price = 0
        trades = 0
        wins = 0
        losses = 0

        for idx in range(21, len(bars)):
            window = bars[: idx + 1]
            signal = self.evaluate_ma_cross([self._bar_to_row(bar) for bar in window], buy_price if qty else None)
            price = bars[idx].close

            if signal.signal == "buy" and qty == 0:
                qty = int(cash // price)
                if qty > 0:
                    cash -= qty * price
                    buy_price = price
            elif signal.signal == "sell" and qty > 0:
                proceeds = qty * price
                cash += proceeds
                trades += 1
                if price > buy_price:
                    wins += 1
                else:
                    losses += 1
                qty = 0
                buy_price = 0

        last_equity = cash + qty * bars[-1].close
        return BacktestResult(
            trades=trades,
            wins=wins,
            losses=losses,
            total_return=(last_equity - initial_cash) / initial_cash,
            last_equity=last_equity,
        )

    @staticmethod
    def _parse_bars(rows: list[dict[str, Any]]) -> list[MarketBar]:
        bars: list[MarketBar] = []
        for row in rows:
            close = Strategy._to_int(row.get("stck_clpr") or row.get("close") or row.get("stck_prpr"))
            volume = Strategy._to_int(row.get("acml_vol") or row.get("volume"))
            date = str(row.get("stck_bsop_date") or row.get("date") or "")
            if close > 0:
                bars.append(MarketBar(date=date, close=close, volume=volume))
        return sorted(bars, key=lambda bar: bar.date)

    @staticmethod
    def _bar_to_row(bar: MarketBar) -> dict[str, Any]:
        return {"stck_bsop_date": bar.date, "stck_clpr": bar.close, "acml_vol": bar.volume}

    @staticmethod
    def _avg(values: list[int]) -> float:
        return sum(values) / len(values)

    @staticmethod
    def _to_int(value: object) -> int:
        try:
            return int(str(value).replace(",", "").strip() or "0")
        except ValueError:
            return 0
