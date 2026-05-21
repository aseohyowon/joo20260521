from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import time
from typing import Any

from database import Database
from kis_api import KISClient


MIN_PRICE = 1_000
MIN_MARKET_CAP = 100_000_000_000
MIN_AVG_TRADING_VALUE20 = 3_000_000_000
MIN_AVG_VOLUME20 = 10_000
CANDIDATE_SCORE = 60
STRONG_CANDIDATE_SCORE = 75


@dataclass(frozen=True)
class StockMeta:
    symbol: str
    name: str
    market: str
    security_type: str = "common"
    is_managed: bool = False
    is_halted: bool = False
    market_cap: int | None = None
    latest_quarter_revenue: int | None = None
    capital_impairment_years: int | None = None
    consecutive_losses: int | None = None


@dataclass(frozen=True)
class ScreenResult:
    symbol: str
    name: str
    market: str
    passed: bool
    score: int
    category: str
    reasons: list[str]
    excludes: list[str]
    risk_flags: list[str]
    payload: dict[str, Any]


class StockScreener:
    def __init__(self, kis: KISClient, db: Database, universe_path: Path | None = None, rate_limit_seconds: float = 0.35) -> None:
        self.kis = kis
        self.db = db
        self.universe_path = universe_path or Path("stock_universe.csv")
        self.rate_limit_seconds = rate_limit_seconds

    def load_universe(self, user_id: int, market: str | None = None) -> list[StockMeta]:
        rows = self._load_csv_universe()
        if not rows:
            symbols = set(self.db.list_watch(user_id)) | {"005930", "000660", "035420", "035720", "005380"}
            rows = [StockMeta(symbol=symbol, name=symbol, market="unknown") for symbol in sorted(symbols)]
        if market:
            market_l = market.lower()
            rows = [row for row in rows if row.market.lower() == market_l]
        return rows

    def scan(self, user_id: int, market: str | None = None, limit: int | None = None) -> list[ScreenResult]:
        metas = self.load_universe(user_id, market)
        self.db.clear_candidates(user_id, market)
        results: list[ScreenResult] = []
        for idx, meta in enumerate(metas):
            if limit is not None and idx >= limit:
                break
            try:
                result = self.evaluate(meta)
            except Exception as exc:
                result = ScreenResult(
                    meta.symbol,
                    meta.name,
                    meta.market,
                    False,
                    0,
                    "error",
                    [],
                    [f"스캔 오류: {exc}"],
                    ["scan_error"],
                    {},
                )
            if result.passed:
                self.db.upsert_candidate(
                    user_id,
                    result.symbol,
                    result.name,
                    result.market,
                    result.score,
                    result.category,
                    result.reasons,
                    result.risk_flags,
                    result.payload,
                )
                self.db.add_watch(user_id, result.symbol)
                results.append(result)
            time.sleep(self.rate_limit_seconds)
        return sorted(results, key=lambda item: item.score, reverse=True)

    def evaluate(self, meta: StockMeta) -> ScreenResult:
        excludes = self._static_excludes(meta)
        rows = self._daily_rows(meta.symbol)
        metrics = self._metrics(rows)
        score = 0
        reasons: list[str] = []
        risk_flags: list[str] = []

        price = metrics["price"]
        market_cap = meta.market_cap or metrics.get("market_cap") or 0

        if price < MIN_PRICE:
            excludes.append("현재가 1,000원 미만")
        if market_cap and market_cap < MIN_MARKET_CAP:
            excludes.append("시가총액 1,000억 원 미만")
        if not market_cap:
            excludes.append("시가총액 확인 불가")
        if metrics["avg_trading_value20"] < MIN_AVG_TRADING_VALUE20:
            excludes.append("20일 평균 거래대금 30억 원 미만")
        if metrics["avg_volume20"] < MIN_AVG_VOLUME20:
            excludes.append("20일 평균 거래량 부족")
        if metrics["drop_from_high60"] < -0.30:
            excludes.append("60일 신고가 대비 30% 이상 하락")
        if metrics["day_change_rate"] >= 0.20:
            excludes.append("당일 20% 이상 급등")
        if meta.latest_quarter_revenue is not None and meta.latest_quarter_revenue <= 0:
            excludes.append("최근 분기 매출 0 이하")
        if meta.capital_impairment_years is not None and meta.capital_impairment_years >= 2:
            excludes.append("최근 2년 연속 자본잠식")
        if meta.consecutive_losses is not None and meta.consecutive_losses > 0:
            risk_flags.append("적자 지속 high_risk")

        if metrics["avg_trading_value20"] >= MIN_AVG_TRADING_VALUE20:
            score += 20
            reasons.append("20일 평균 거래대금 우수")
        if metrics["price_above_ma20"]:
            score += 15
            reasons.append("현재가가 20일선 위")
        if metrics["ma5_above_ma20"]:
            score += 15
            reasons.append("5일선 > 20일선")
        if metrics["volume_above_avg5"]:
            score += 15
            reasons.append("거래량이 5일 평균보다 증가")
        if metrics["near_high20"]:
            score += 10
            reasons.append("최근 20일 고점 돌파 근접")
        if 40 <= metrics["rsi14"] <= 65:
            score += 10
            reasons.append(f"RSI 선호 구간: {metrics['rsi14']:.1f}")
        if market_cap >= MIN_MARKET_CAP:
            score += 10
            reasons.append("시가총액 1,000억 원 이상")
        if metrics["three_of_five_value_up"]:
            reasons.append("최근 5거래일 중 3일 이상 거래대금 증가")
        if metrics["day_change_rate"] >= 0.15:
            score -= 20
            risk_flags.append("당일 15% 이상 급등")
        if metrics["five_day_change_rate"] >= 0.30:
            score -= 20
            risk_flags.append("최근 5일 30% 이상 급등")

        passed = not excludes and score >= CANDIDATE_SCORE
        category = "strong_candidate" if score >= STRONG_CANDIDATE_SCORE and passed else "candidate" if passed else "rejected"
        payload = {**metrics, "market_cap": market_cap, "security_type": meta.security_type}
        return ScreenResult(meta.symbol, meta.name, meta.market, passed, score, category, reasons, excludes, risk_flags, payload)

    def _daily_rows(self, symbol: str) -> list[dict[str, Any]]:
        end = datetime.now().date()
        start = end - timedelta(days=100)
        rows = self.kis.get_daily_prices(symbol, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
        if len(rows) < 60:
            raise ValueError(f"{symbol}: not enough daily bars for screening")
        return rows

    def _metrics(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        closes = [self._to_int(row.get("stck_clpr")) for row in rows if self._to_int(row.get("stck_clpr")) > 0]
        volumes = [self._to_int(row.get("acml_vol")) for row in rows][-len(closes):]
        trading_values = [close * volume for close, volume in zip(closes, volumes)]
        price = closes[-1]
        prev_price = closes[-2]
        ma5 = self._avg(closes[-5:])
        ma20 = self._avg(closes[-20:])
        avg_volume5 = self._avg(volumes[-6:-1])
        avg_volume20 = self._avg(volumes[-20:])
        avg_trading_value20 = self._avg(trading_values[-20:])
        high20 = max(closes[-20:])
        high60 = max(closes[-60:])
        rsi14 = self._rsi(closes[-15:])
        recent_values = trading_values[-5:]
        value_up_days = sum(1 for prev, cur in zip(recent_values, recent_values[1:]) if cur > prev)
        return {
            "price": price,
            "ma5": ma5,
            "ma20": ma20,
            "avg_volume5": avg_volume5,
            "avg_volume20": avg_volume20,
            "avg_trading_value20": avg_trading_value20,
            "high20": high20,
            "high60": high60,
            "rsi14": rsi14,
            "day_change_rate": (price - prev_price) / prev_price if prev_price else 0,
            "five_day_change_rate": (price - closes[-6]) / closes[-6] if closes[-6] else 0,
            "drop_from_high60": (price - high60) / high60 if high60 else 0,
            "price_above_ma20": price > ma20,
            "ma5_above_ma20": ma5 > ma20,
            "volume_above_avg5": volumes[-1] > avg_volume5,
            "near_high20": price >= high20 * 0.97,
            "three_of_five_value_up": value_up_days >= 3,
        }

    def _static_excludes(self, meta: StockMeta) -> list[str]:
        excludes: list[str] = []
        market = meta.market.lower()
        name = meta.name.lower()
        security_type = meta.security_type.lower()
        if market not in {"kospi", "kosdaq"}:
            excludes.append("코스피/코스닥 확인 불가")
        if security_type not in {"common", "ordinary", "stock", ""}:
            excludes.append("보통주가 아님")
        blocked_words = ["etf", "etn", "spac", "스팩", "우선주", "리츠"]
        if any(word in name for word in blocked_words):
            excludes.append("ETF/ETN/스팩/우선주 계열 제외")
        if meta.is_managed:
            excludes.append("관리종목 제외")
        if meta.is_halted:
            excludes.append("거래정지 종목 제외")
        return excludes

    def _load_csv_universe(self) -> list[StockMeta]:
        path = self.universe_path
        if not path.exists():
            example_path = Path("stock_universe.example.csv")
            path = example_path if example_path.exists() else path
        if not path.exists():
            return []
        rows: list[StockMeta] = []
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            for row in csv.DictReader(fp):
                symbol = (row.get("symbol") or "").strip().zfill(6)
                if not symbol or not symbol.isdigit():
                    continue
                rows.append(
                    StockMeta(
                        symbol=symbol,
                        name=(row.get("name") or symbol).strip(),
                        market=(row.get("market") or "unknown").strip().lower(),
                        security_type=(row.get("security_type") or "common").strip().lower(),
                        is_managed=self._to_bool(row.get("is_managed")),
                        is_halted=self._to_bool(row.get("is_halted")),
                        market_cap=self._optional_int(row.get("market_cap")),
                        latest_quarter_revenue=self._optional_int(row.get("latest_quarter_revenue")),
                        capital_impairment_years=self._optional_int(row.get("capital_impairment_years")),
                        consecutive_losses=self._optional_int(row.get("consecutive_losses")),
                    )
                )
        return rows

    @staticmethod
    def _avg(values: list[int]) -> float:
        return sum(values) / len(values) if values else 0

    @staticmethod
    def _rsi(closes: list[int]) -> float:
        gains: list[int] = []
        losses: list[int] = []
        for prev, cur in zip(closes, closes[1:]):
            diff = cur - prev
            if diff >= 0:
                gains.append(diff)
            else:
                losses.append(abs(diff))
        avg_gain = sum(gains) / 14 if gains else 0
        avg_loss = sum(losses) / 14 if losses else 0
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100 - (100 / (1 + rs))

    @staticmethod
    def _optional_int(value: object) -> int | None:
        raw = str(value or "").replace(",", "").strip()
        if raw == "":
            return None
        try:
            return int(float(raw))
        except ValueError:
            return None

    @staticmethod
    def _to_int(value: object) -> int:
        try:
            return int(float(str(value).replace(",", "").strip() or "0"))
        except ValueError:
            return 0

    @staticmethod
    def _to_bool(value: object) -> bool:
        return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}
