from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Awaitable, Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from config import Settings
from database import Database
from kis_api import KISAPIError, KISClient
from risk_manager import RiskManager
from strategy import STRATEGY_COMMAND_NAME, STRATEGY_NAME, Strategy, StrategySignal
from stock_screener import StockScreener

logger = logging.getLogger(__name__)


class TelegramStockBot:
    def __init__(self, settings: Settings, db: Database, kis: KISClient, risk: RiskManager, strategy: Strategy) -> None:
        self.settings = settings
        self.db = db
        self.kis = kis
        self.risk = risk
        self.strategy = strategy
        self.screener = StockScreener(kis, db)
        self.app = Application.builder().token(settings.telegram_bot_token).build()
        self._register_handlers()

    def _register_handlers(self) -> None:
        self.app.add_handler(CommandHandler("start", self.start))
        self.app.add_handler(CommandHandler("help", self.help))
        self.app.add_handler(CommandHandler("price", self.price))
        self.app.add_handler(CommandHandler("balance", self.balance))
        self.app.add_handler(CommandHandler("watch", self.watch))
        self.app.add_handler(CommandHandler("buy", self.buy))
        self.app.add_handler(CommandHandler("sell", self.sell))
        self.app.add_handler(CommandHandler("confirm", self.confirm))
        self.app.add_handler(CommandHandler("cancel", self.cancel))
        self.app.add_handler(CommandHandler("status", self.status))
        self.app.add_handler(CommandHandler("risk", self.risk_command))
        self.app.add_handler(CommandHandler("setrisk", self.setrisk))
        self.app.add_handler(CommandHandler("strategy", self.strategy_command))
        self.app.add_handler(CommandHandler("signal", self.signal_command))
        self.app.add_handler(CommandHandler("backtest", self.backtest_command))
        self.app.add_handler(CommandHandler("scan", self.scan_command))
        self.app.add_handler(CommandHandler("candidates", self.candidates_command))
        self.app.add_handler(CommandHandler("why", self.why_command))
        self.app.add_handler(CommandHandler("remove", self.remove_command))
        self.app.add_handler(CallbackQueryHandler(self.button_callback))
        self.app.add_error_handler(self.error_handler)

    async def run(self) -> None:
        await self.app.initialize()
        if self.app.job_queue:
            self.app.job_queue.run_repeating(self.scan_enabled_strategies, interval=300, first=20)
        await self.app.start()
        await self.app.updater.start_polling()
        await asyncio.Event().wait()

    def authorized(handler: Callable[["TelegramStockBot", Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]):
        async def wrapper(self: "TelegramStockBot", update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            user = update.effective_user
            if user is None:
                return
            if self.settings.telegram_allowed_user_ids and user.id not in self.settings.telegram_allowed_user_ids:
                await update.effective_message.reply_text("허용되지 않은 사용자입니다.")
                return
            if update.effective_message and update.effective_message.text:
                self.db.log_app_event("telegram_command", update.effective_message.text, user.id)
            await handler(self, update, context)

        return wrapper

    @authorized
    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("주식 자동매매 봇이 실행 중입니다. /help 로 명령어를 확인하세요.")

    @authorized
    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(
            "\n".join(
                [
                    "/price 005930 - 현재가 조회",
                    "/balance - 잔고 조회",
                    "/watch add 005930 - 관심종목 추가",
                    "/watch remove 005930 - 관심종목 삭제",
                    "/buy 005930 10 market - 매수 요청",
                    "/sell 005930 10 market - 매도 요청",
                    "/confirm - 대기 주문 실행",
                    "/cancel - 대기 주문 취소",
                    "/strategy ma_cross on - 이동평균 전략 켜기",
                    "/strategy ma_cross off - 이동평균 전략 끄기",
                    "/signal 005930 - 전략 신호 확인",
                    "/backtest 005930 - 최근 6개월 간단 백테스트",
                    "/scan - 후보 종목 스캔",
                    "/scan kospi - 코스피 후보 스캔",
                    "/scan kosdaq - 코스닥 후보 스캔",
                    "/candidates - 현재 후보 목록",
                    "/why 005930 - 후보 선정 이유",
                    "/remove 005930 - 후보에서 제거",
                    "/status - 봇/전략 상태",
                    "/risk - 리스크 설정",
                ]
            )
        )

    @authorized
    async def price(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        symbol = self._symbol_arg(context.args)
        if symbol is None:
            await update.message.reply_text("사용법: /price 005930")
            return
        data = await asyncio.to_thread(self.kis.get_price, symbol)
        output = data.get("output", {})
        current = output.get("stck_prpr", "N/A")
        name = output.get("hts_kor_isnm", symbol)
        await update.message.reply_text(f"{name}({symbol}) 현재가: {current}원")

    @authorized
    async def balance(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        data = await asyncio.to_thread(self.kis.get_balance)
        await update.message.reply_text(self._format_balance(data))

    @authorized
    async def watch(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if len(context.args) < 1:
            watches = self.db.list_watch(user_id)
            await update.message.reply_text("관심종목: " + (", ".join(watches) if watches else "없음"))
            return
        action = context.args[0]
        symbol = self._symbol_arg(context.args[1:])
        if action not in {"add", "remove"} or symbol is None:
            await update.message.reply_text("사용법: /watch add 005930 또는 /watch remove 005930")
            return
        if action == "add":
            self.db.add_watch(user_id, symbol)
            await update.message.reply_text(f"{symbol} 관심종목 추가 완료")
        else:
            removed = self.db.remove_watch(user_id, symbol)
            await update.message.reply_text(f"{symbol} 삭제 완료" if removed else f"{symbol}은 관심종목에 없습니다.")

    @authorized
    async def buy(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._create_order_request(update, context, "buy")

    @authorized
    async def sell(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._create_order_request(update, context, "sell")

    async def _create_order_request(self, update: Update, context: ContextTypes.DEFAULT_TYPE, side: str) -> None:
        parsed = self._parse_order_args(context.args)
        if parsed is None:
            await update.message.reply_text(f"사용법: /{side} 005930 10 market 또는 /{side} 005930 10 limit 70000")
            return
        symbol, quantity, order_type, price = parsed
        await self._save_pending_order(update.effective_message, update.effective_user.id, side, symbol, quantity, order_type, price)

    async def _save_pending_order(
        self, message, user_id: int, side: str, symbol: str, quantity: int, order_type: str, price: int = 0
    ) -> None:
        decision = self.risk.validate_order_request(user_id, side, symbol, quantity, order_type, price)
        if not decision.allowed:
            await message.reply_text(f"주문 요청 거절: {decision.reason}")
            return
        order = self.db.create_pending_order(user_id, side, symbol, quantity, order_type, price)
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("확인", callback_data="confirm"), InlineKeyboardButton("취소", callback_data="cancel")]]
        )
        await message.reply_text(
            f"대기 주문 #{order.id} 저장 완료\n"
            f"{side.upper()} {symbol} {quantity}주 {order_type} {price if price else ''}\n"
            "/confirm 입력 또는 확인 버튼을 눌러야 실행됩니다.",
            reply_markup=keyboard,
        )

    @authorized
    async def confirm(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._execute_pending_order(update)

    @authorized
    async def cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        order = self.db.get_pending_order(update.effective_user.id)
        if order is None:
            await update.message.reply_text("취소할 대기 주문이 없습니다.")
            return
        self.db.update_pending_status(order.id, "cancelled")
        await update.message.reply_text(f"대기 주문 #{order.id} 취소 완료")

    async def button_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        await query.answer()
        if self.settings.telegram_allowed_user_ids and query.from_user.id not in self.settings.telegram_allowed_user_ids:
            await query.edit_message_text("허용되지 않은 사용자입니다.")
            return
        if query.data == "confirm":
            await self._execute_pending_order(update)
        elif query.data == "cancel":
            order = self.db.get_pending_order(query.from_user.id)
            if order:
                self.db.update_pending_status(order.id, "cancelled")
            await query.edit_message_text("주문 요청을 취소했습니다.")

    async def _execute_pending_order(self, update: Update) -> None:
        message = update.effective_message
        user_id = update.effective_user.id
        order = self.db.get_pending_order(user_id)
        if order is None:
            await message.reply_text("실행할 대기 주문이 없습니다.")
            return
        estimated_price = await self._estimate_price(order.symbol)
        decision = self.risk.validate_before_execution(user_id, order, estimated_price)
        if not decision.allowed:
            await message.reply_text(f"주문 실행 거절: {decision.reason}")
            return
        balance_data = await asyncio.to_thread(self.kis.get_balance)
        current_equity = self._extract_current_equity(balance_data)
        loss_decision = self.risk.validate_daily_loss(user_id, current_equity)
        if not loss_decision.allowed:
            await message.reply_text(f"주문 실행 거절: {loss_decision.reason}")
            return
        result = await asyncio.to_thread(
            self.kis.place_order, order.side, order.symbol, order.quantity, order.order_type, order.price
        )
        self.db.log_order(
            user_id,
            order.side,
            order.symbol,
            order.quantity,
            order.order_type,
            order.price,
            self.settings.safe_mode,
            self.settings.kis_env,
            result,
        )
        self.db.update_pending_status(order.id, "executed")
        await message.reply_text(f"주문 처리 완료: 대기 주문 #{order.id}\n결과: {result}")

    @authorized
    async def strategy_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if len(context.args) != 2 or context.args[0] != STRATEGY_COMMAND_NAME or context.args[1] not in {"on", "off"}:
            await update.message.reply_text("사용법: /strategy ma_cross on 또는 /strategy ma_cross off")
            return
        if not self.settings.is_paper:
            await update.message.reply_text("ma_cross_strategy는 모의투자 전용입니다. KIS_ENV=paper로 설정하세요.")
            return
        enabled = context.args[1] == "on"
        self.strategy.set_ma_cross_enabled(update.effective_user.id, enabled)
        await update.message.reply_text(f"ma_cross_strategy가 {'켜졌습니다' if enabled else '꺼졌습니다'}.")

    @authorized
    async def signal_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        symbol = self._symbol_arg(context.args)
        if symbol is None:
            await update.message.reply_text("사용법: /signal 005930")
            return
        try:
            signal = await self._evaluate_and_log_signal(update.effective_user.id, symbol)
        except ValueError as exc:
            await update.message.reply_text(str(exc))
            return
        await update.message.reply_text(self._format_signal(symbol, signal))
        if signal.is_trade_signal:
            await self._create_strategy_pending_order(update.effective_message, update.effective_user.id, symbol, signal)

    @authorized
    async def scan_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        market = context.args[0].lower() if context.args else None
        if market not in {None, "kospi", "kosdaq"}:
            await update.message.reply_text("사용법: /scan, /scan kospi, 또는 /scan kosdaq")
            return
        await update.message.reply_text("종목을 스캔합니다. API 호출 제한 때문에 시간이 조금 걸릴 수 있습니다.")
        results = await asyncio.to_thread(self.screener.scan, update.effective_user.id, market)
        if not results:
            await update.message.reply_text("필터를 통과한 후보 종목이 없습니다.")
            return
        await update.message.reply_text(self._format_scan_results(results[:10]))

    @authorized
    async def candidates_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        candidates = self.db.list_candidates(update.effective_user.id, limit=20)
        if not candidates:
            await update.message.reply_text("현재 후보가 없습니다. 먼저 /scan 을 실행하세요.")
            return
        await update.message.reply_text(self._format_candidates(candidates))

    @authorized
    async def why_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        symbol = self._symbol_arg(context.args)
        if symbol is None:
            await update.message.reply_text("사용법: /why 005930")
            return
        candidate = self.db.get_candidate(update.effective_user.id, symbol)
        if candidate is None:
            await update.message.reply_text(f"{symbol}은 현재 후보가 아닙니다. 먼저 /scan 을 실행하세요.")
            return
        await update.message.reply_text(self._format_candidate_detail(candidate))

    @authorized
    async def remove_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        symbol = self._symbol_arg(context.args)
        if symbol is None:
            await update.message.reply_text("사용법: /remove 005930")
            return
        removed = self.db.remove_candidate(update.effective_user.id, symbol)
        self.db.remove_watch(update.effective_user.id, symbol)
        await update.message.reply_text(f"{symbol} 후보 제거 완료" if removed else f"{symbol}은 후보 목록에 없습니다.")

    @authorized
    async def backtest_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        symbol = self._symbol_arg(context.args)
        if symbol is None:
            await update.message.reply_text("사용법: /backtest 005930")
            return
        rows = await asyncio.to_thread(self._get_daily_prices, symbol, 210)
        result = self.strategy.backtest_ma_cross(rows)
        win_rate = (result.wins / result.trades) if result.trades else 0
        await update.message.reply_text(
            "\n".join(
                [
                    f"{symbol} ma_cross_strategy 최근 6개월 간단 백테스트",
                    f"거래 횟수: {result.trades}",
                    f"승/패: {result.wins}/{result.losses}",
                    f"승률: {win_rate:.2%}",
                    f"수익률: {result.total_return:.2%}",
                    f"초기 100만원 기준 최종 평가금액: {result.last_equity:,.0f}원",
                ]
            )
        )

    async def scan_enabled_strategies(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.settings.is_paper:
            return
        for user_id in self.db.list_enabled_strategy_users(STRATEGY_NAME):
            if self.db.get_pending_order(user_id) is not None:
                continue
            for symbol in self.db.list_strong_candidate_symbols(user_id):
                try:
                    signal = await self._evaluate_and_log_signal(user_id, symbol)
                    if signal.is_trade_signal:
                        qty = await self._strategy_quantity(user_id, symbol, signal)
                        if qty <= 0:
                            await context.bot.send_message(user_id, self._format_signal(symbol, signal) + "\n주문 미생성: 주문 가능한 수량이 없습니다.")
                            continue
                        order = self.db.create_pending_order(user_id, signal.signal, symbol, qty, "market", 0)
                        keyboard = InlineKeyboardMarkup(
                            [[InlineKeyboardButton("확인", callback_data="confirm"), InlineKeyboardButton("취소", callback_data="cancel")]]
                        )
                        await context.bot.send_message(
                            user_id,
                            self._format_signal(symbol, signal)
                            + f"\n대기 주문 #{order.id}: {signal.signal.upper()} {qty}주 시장가\n/confirm 입력 시 실행됩니다.",
                            reply_markup=keyboard,
                        )
                except Exception:
                    logger.exception("Strategy scan failed for user=%s symbol=%s", user_id, symbol)
                    await context.bot.send_message(user_id, f"{symbol} 전략 스캔 중 오류가 발생했습니다. 로그를 확인하세요.")

    async def _evaluate_and_log_signal(self, user_id: int, symbol: str) -> StrategySignal:
        self.strategy.require_candidate(user_id, symbol)
        rows = await asyncio.to_thread(self._get_daily_prices, symbol, 90)
        balance_data = await asyncio.to_thread(self.kis.get_balance)
        buy_price = self._position_buy_price(balance_data, symbol)
        signal = self.strategy.evaluate_ma_cross(rows, buy_price)
        self.db.log_strategy_signal(
            user_id,
            STRATEGY_NAME,
            symbol,
            signal.signal,
            signal.strength,
            signal.reason,
            signal.price,
            signal.to_payload(),
        )
        return signal

    async def _create_strategy_pending_order(self, message, user_id: int, symbol: str, signal: StrategySignal) -> None:
        if not self.settings.is_paper:
            await message.reply_text("대기 주문 미생성: ma_cross_strategy는 모의투자 전용입니다.")
            return
        qty = await self._strategy_quantity(user_id, symbol, signal)
        if qty <= 0:
            await message.reply_text("대기 주문 미생성: 주문 가능한 수량 또는 가격이 없습니다.")
            return
        await self._save_pending_order(message, user_id, signal.signal, symbol, qty, "market", 0)

    async def _strategy_quantity(self, user_id: int, symbol: str, signal: StrategySignal) -> int:
        if signal.signal == "buy":
            return max(1, self.settings.max_buy_amount_per_symbol // max(signal.price, 1))
        balance_data = await asyncio.to_thread(self.kis.get_balance)
        return self._position_quantity(balance_data, symbol)

    @authorized
    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        await update.message.reply_text(
            "\n".join(
                [
                    f"KIS_ENV: {self.settings.kis_env}",
                    f"SAFE_MODE: {self.settings.safe_mode}",
                    f"장 운영시간 내: {self.risk.is_market_open()}",
                    f"오늘 주문 수: {self.db.count_orders_today(user_id)} / {self.settings.daily_max_orders}",
                    f"ma_cross_strategy: {'ON' if self.strategy.is_ma_cross_enabled(user_id) else 'OFF'}",
                    f"후보 종목 수: {len(self.db.list_candidates(user_id))}",
                    "전략은 5분마다 strong_candidate만 스캔합니다.",
                ]
            )
        )

    @authorized
    async def risk_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        loss_line = self.risk.daily_loss_status()
        try:
            balance_data = await asyncio.to_thread(self.kis.get_balance)
            equity = self._extract_current_equity(balance_data)
            if equity > 0:
                loss_line += f"\n현재 평가금액: {equity:,}원"
        except Exception:
            logger.exception("Failed to fetch balance for risk command")
        await update.message.reply_text(
            "\n".join(
                [
                    self.strategy.describe(update.effective_user.id),
                    loss_line,
                    f"종목당 최대 매수금: {self.settings.max_buy_amount_per_symbol:,}원",
                    f"하루 최대 주문 횟수: {self.settings.daily_max_orders}",
                ]
            )
        )

    @authorized
    async def setrisk(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if len(context.args) != 2:
            await update.message.reply_text("사용법: /setrisk 0.03 0.05")
            return
        stop_loss_rate = float(context.args[0])
        take_profit_rate = float(context.args[1])
        self.strategy.set_stop_take(update.effective_user.id, stop_loss_rate, take_profit_rate)
        await update.message.reply_text("손절/익절 설정 저장 완료")

    async def error_handler(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.exception("Telegram handler failed", exc_info=context.error)
        user_id = update.effective_user.id if isinstance(update, Update) and update.effective_user else None
        self.db.log_app_event("api_error", str(context.error), user_id)
        if isinstance(update, Update) and update.effective_message:
            message = "오류가 발생했습니다."
            if isinstance(context.error, KISAPIError):
                message = f"KIS API 오류: {context.error}"
            await update.effective_message.reply_text(message)

    def _get_daily_prices(self, symbol: str, days: int) -> list[dict]:
        end = datetime.now().date()
        start = end - timedelta(days=days)
        return self.kis.get_daily_prices(symbol, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))

    async def _estimate_price(self, symbol: str) -> int | None:
        try:
            data = await asyncio.to_thread(self.kis.get_price, symbol)
            return self._to_int(data.get("output", {}).get("stck_prpr", "0"))
        except Exception:
            logger.exception("Failed to estimate price for %s", symbol)
            return None

    @staticmethod
    def _format_signal(symbol: str, signal: StrategySignal) -> str:
        signal_name = {"buy": "매수", "sell": "매도", "hold": "관망"}.get(signal.signal, signal.signal)
        strength_name = {"strong": "강함", "normal": "보통", "risk": "리스크", "none": "없음"}.get(signal.strength, signal.strength)
        return "\n".join(
            [
                f"{symbol} ma_cross_strategy 신호: {signal_name} ({strength_name})",
                f"이유: {signal.reason}",
                f"현재가: {signal.price:,}원",
                f"5일선/20일선: {signal.ma5:,.1f} / {signal.ma20:,.1f}",
                f"거래량/5일평균: {signal.volume:,} / {signal.avg_volume5:,.0f}",
            ]
        )

    @staticmethod
    def _format_scan_results(results: list) -> str:
        lines = ["스캔 결과"]
        for idx, item in enumerate(results, start=1):
            lines.append(f"{idx}. {item.symbol} {item.name} score {item.score} ({item.category})")
            for reason in item.reasons[:4]:
                lines.append(f"- {reason}")
            if item.risk_flags:
                lines.append("- 위험 플래그: " + ", ".join(item.risk_flags))
        return "\n".join(lines)

    @staticmethod
    def _format_candidates(candidates: list[dict]) -> str:
        lines = ["현재 후보 종목"]
        for idx, item in enumerate(candidates, start=1):
            lines.append(f"{idx}. {item['symbol']} {item['name']} score {item['score']} ({item['category']})")
        return "\n".join(lines)

    @staticmethod
    def _format_candidate_detail(candidate: dict) -> str:
        payload = candidate["payload"]
        lines = [
            f"{candidate['symbol']} {candidate['name']} score {candidate['score']} ({candidate['category']})",
            f"시장: {candidate['market']}",
            f"현재가: {payload.get('price', 0):,}원",
            f"20일 평균 거래대금: {payload.get('avg_trading_value20', 0):,.0f}원",
            f"RSI14: {payload.get('rsi14', 0):.1f}",
            "선정 이유:",
        ]
        lines.extend(f"- {reason}" for reason in candidate["reasons"])
        if candidate["risk_flags"]:
            lines.append("위험 플래그:")
            lines.extend(f"- {flag}" for flag in candidate["risk_flags"])
        return "\n".join(lines)

    @staticmethod
    def _format_balance(balance_data: dict) -> str:
        stocks = balance_data.get("output1", [])
        summary = balance_data.get("output2", [{}])[0] if balance_data.get("output2") else {}
        lines = ["잔고"]
        for item in stocks[:20]:
            qty = TelegramStockBot._to_int(item.get("hldg_qty", 0))
            if qty == 0:
                continue
            lines.append(f"{item.get('pdno')} {item.get('prdt_name', '')}: {qty}주")
        lines.append(f"평가금액: {summary.get('tot_evlu_amt') or summary.get('scts_evlu_amt') or 'N/A'}")
        return "\n".join(lines)

    @classmethod
    def _extract_current_equity(cls, balance_data: dict) -> int:
        summary = balance_data.get("output2", [{}])[0] if balance_data.get("output2") else {}
        for key in ("tot_evlu_amt", "scts_evlu_amt", "nass_amt"):
            value = cls._to_int(summary.get(key, 0))
            if value > 0:
                return value
        return 0

    @classmethod
    def _position_buy_price(cls, balance_data: dict, symbol: str) -> int | None:
        for item in balance_data.get("output1", []):
            if item.get("pdno") == symbol and cls._to_int(item.get("hldg_qty", 0)) > 0:
                price = cls._to_int(item.get("pchs_avg_pric") or item.get("pchs_avg_prc") or item.get("avg_prvs"))
                return price if price > 0 else None
        return None

    @classmethod
    def _position_quantity(cls, balance_data: dict, symbol: str) -> int:
        for item in balance_data.get("output1", []):
            if item.get("pdno") == symbol:
                return cls._to_int(item.get("hldg_qty", 0))
        return 0

    @staticmethod
    def _to_int(value: object) -> int:
        try:
            return int(str(value).replace(",", "").strip() or "0")
        except ValueError:
            return 0

    @staticmethod
    def _symbol_arg(args: list[str]) -> str | None:
        if not args:
            return None
        symbol = args[0].strip()
        if not symbol.isdigit() or len(symbol) != 6:
            return None
        return symbol

    @staticmethod
    def _parse_order_args(args: list[str]) -> tuple[str, int, str, int] | None:
        if len(args) < 3:
            return None
        symbol = args[0]
        if not symbol.isdigit() or len(symbol) != 6:
            return None
        try:
            quantity = int(args[1])
        except ValueError:
            return None
        order_type = args[2].lower()
        price = 0
        if order_type == "limit":
            if len(args) < 4:
                return None
            try:
                price = int(args[3])
            except ValueError:
                return None
        return symbol, quantity, order_type, price
