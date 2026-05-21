from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, date
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterator


@dataclass(frozen=True)
class PendingOrder:
    id: int
    user_id: int
    side: str
    symbol: str
    quantity: int
    order_type: str
    price: int
    status: str
    created_at: str


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True) if self.path.parent != Path(".") else None
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS watchlist (
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, symbol)
                );

                CREATE TABLE IF NOT EXISTS pending_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    side TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    order_type TEXT NOT NULL,
                    price INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS order_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    side TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    order_type TEXT NOT NULL,
                    price INTEGER NOT NULL,
                    safe_mode INTEGER NOT NULL,
                    kis_env TEXT NOT NULL,
                    result TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS risk_settings (
                    user_id INTEGER PRIMARY KEY,
                    stop_loss_rate REAL,
                    take_profit_rate REAL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_equity_snapshots (
                    user_id INTEGER NOT NULL,
                    trade_date TEXT NOT NULL,
                    opening_equity INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, trade_date)
                );

                CREATE TABLE IF NOT EXISTS strategy_status (
                    user_id INTEGER NOT NULL,
                    strategy_name TEXT NOT NULL,
                    enabled INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, strategy_name)
                );

                CREATE TABLE IF NOT EXISTS strategy_signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    strategy_name TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    signal TEXT NOT NULL,
                    strength TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    price INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS candidates (
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    name TEXT NOT NULL,
                    market TEXT NOT NULL,
                    score INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    reasons TEXT NOT NULL,
                    risk_flags TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, symbol)
                );

                CREATE TABLE IF NOT EXISTS dashboard_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def add_watch(self, user_id: int, symbol: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO watchlist(user_id, symbol, created_at) VALUES (?, ?, ?)",
                (user_id, symbol, datetime.now().isoformat(timespec="seconds")),
            )

    def remove_watch(self, user_id: int, symbol: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM watchlist WHERE user_id = ? AND symbol = ?", (user_id, symbol))
            return cur.rowcount > 0

    def list_watch(self, user_id: int) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT symbol FROM watchlist WHERE user_id = ? ORDER BY symbol",
                (user_id,),
            ).fetchall()
        return [row["symbol"] for row in rows]

    def create_pending_order(
        self, user_id: int, side: str, symbol: str, quantity: int, order_type: str, price: int = 0
    ) -> PendingOrder:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                "UPDATE pending_orders SET status = 'cancelled' WHERE user_id = ? AND status = 'pending'",
                (user_id,),
            )
            cur = conn.execute(
                """
                INSERT INTO pending_orders(user_id, side, symbol, quantity, order_type, price, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (user_id, side, symbol, quantity, order_type, price, now),
            )
            order_id = int(cur.lastrowid)
        return PendingOrder(order_id, user_id, side, symbol, quantity, order_type, price, "pending", now)

    def get_pending_order(self, user_id: int) -> PendingOrder | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM pending_orders
                WHERE user_id = ? AND status = 'pending'
                ORDER BY id DESC LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        if row is None:
            return None
        return PendingOrder(**dict(row))

    def update_pending_status(self, order_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE pending_orders SET status = ? WHERE id = ?", (status, order_id))

    def log_order(
        self,
        user_id: int,
        side: str,
        symbol: str,
        quantity: int,
        order_type: str,
        price: int,
        safe_mode: bool,
        kis_env: str,
        result: dict[str, Any],
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO order_logs(
                    user_id, side, symbol, quantity, order_type, price, safe_mode, kis_env, result, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    side,
                    symbol,
                    quantity,
                    order_type,
                    price,
                    int(safe_mode),
                    kis_env,
                    json.dumps(result, ensure_ascii=False),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def count_orders_today(self, user_id: int) -> int:
        start = date.today().isoformat()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM order_logs WHERE user_id = ? AND created_at >= ?",
                (user_id, start),
            ).fetchone()
        return int(row["cnt"])

    def set_risk_settings(self, user_id: int, stop_loss_rate: float | None, take_profit_rate: float | None) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO risk_settings(user_id, stop_loss_rate, take_profit_rate, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    stop_loss_rate = excluded.stop_loss_rate,
                    take_profit_rate = excluded.take_profit_rate,
                    updated_at = excluded.updated_at
                """,
                (user_id, stop_loss_rate, take_profit_rate, datetime.now().isoformat(timespec="seconds")),
            )

    def get_risk_settings(self, user_id: int) -> dict[str, float | None]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT stop_loss_rate, take_profit_rate FROM risk_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return {"stop_loss_rate": None, "take_profit_rate": None}
        return {"stop_loss_rate": row["stop_loss_rate"], "take_profit_rate": row["take_profit_rate"]}

    def get_or_create_opening_equity(self, user_id: int, trade_date: str, current_equity: int) -> int:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT opening_equity FROM daily_equity_snapshots
                WHERE user_id = ? AND trade_date = ?
                """,
                (user_id, trade_date),
            ).fetchone()
            if row is not None:
                return int(row["opening_equity"])
            conn.execute(
                """
                INSERT INTO daily_equity_snapshots(user_id, trade_date, opening_equity, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, trade_date, current_equity, datetime.now().isoformat(timespec="seconds")),
            )
            return current_equity

    def set_strategy_enabled(self, user_id: int, strategy_name: str, enabled: bool) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO strategy_status(user_id, strategy_name, enabled, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, strategy_name) DO UPDATE SET
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (user_id, strategy_name, int(enabled), datetime.now().isoformat(timespec="seconds")),
            )

    def is_strategy_enabled(self, user_id: int, strategy_name: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT enabled FROM strategy_status WHERE user_id = ? AND strategy_name = ?",
                (user_id, strategy_name),
            ).fetchone()
        return bool(row["enabled"]) if row is not None else False

    def list_enabled_strategy_users(self, strategy_name: str) -> list[int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT user_id FROM strategy_status WHERE strategy_name = ? AND enabled = 1",
                (strategy_name,),
            ).fetchall()
        return [int(row["user_id"]) for row in rows]

    def log_strategy_signal(
        self,
        user_id: int,
        strategy_name: str,
        symbol: str,
        signal: str,
        strength: str,
        reason: str,
        price: int,
        payload: dict[str, Any],
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO strategy_signals(
                    user_id, strategy_name, symbol, signal, strength, reason, price, payload, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    strategy_name,
                    symbol,
                    signal,
                    strength,
                    reason,
                    price,
                    json.dumps(payload, ensure_ascii=False),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def upsert_candidate(
        self,
        user_id: int,
        symbol: str,
        name: str,
        market: str,
        score: int,
        category: str,
        reasons: list[str],
        risk_flags: list[str],
        payload: dict[str, Any],
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO candidates(
                    user_id, symbol, name, market, score, category, reasons, risk_flags, payload, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, symbol) DO UPDATE SET
                    name = excluded.name,
                    market = excluded.market,
                    score = excluded.score,
                    category = excluded.category,
                    reasons = excluded.reasons,
                    risk_flags = excluded.risk_flags,
                    payload = excluded.payload,
                    created_at = excluded.created_at
                """,
                (
                    user_id,
                    symbol,
                    name,
                    market,
                    score,
                    category,
                    json.dumps(reasons, ensure_ascii=False),
                    json.dumps(risk_flags, ensure_ascii=False),
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )

    def clear_candidates(self, user_id: int, market: str | None = None) -> None:
        with self.connect() as conn:
            if market:
                conn.execute("DELETE FROM candidates WHERE user_id = ? AND lower(market) = lower(?)", (user_id, market))
            else:
                conn.execute("DELETE FROM candidates WHERE user_id = ?", (user_id,))

    def list_candidates(self, user_id: int, limit: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM candidates WHERE user_id = ? ORDER BY score DESC, symbol ASC"
        params: tuple[Any, ...] = (user_id,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (user_id, limit)
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._candidate_from_row(row) for row in rows]

    def get_candidate(self, user_id: int, symbol: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM candidates WHERE user_id = ? AND symbol = ?",
                (user_id, symbol),
            ).fetchone()
        return self._candidate_from_row(row) if row else None

    def remove_candidate(self, user_id: int, symbol: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM candidates WHERE user_id = ? AND symbol = ?", (user_id, symbol))
            return cur.rowcount > 0

    def list_strong_candidate_symbols(self, user_id: int) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT symbol FROM candidates
                WHERE user_id = ? AND category = 'strong_candidate'
                ORDER BY score DESC, symbol ASC
                """,
                (user_id,),
            ).fetchall()
        return [row["symbol"] for row in rows]

    def set_cache(self, key: str, payload: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_cache(cache_key, payload, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(payload, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")),
            )

    def get_cache(self, key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT payload, updated_at FROM dashboard_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload"])
        payload["_updated_at"] = row["updated_at"]
        return payload

    def log_app_event(
        self,
        event_type: str,
        message: str,
        user_id: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_logs(user_id, event_type, message, payload, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    event_type,
                    message,
                    json.dumps(payload or {}, ensure_ascii=False),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def list_app_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM app_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        logs = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.get("payload") or "{}")
            logs.append(item)
        return logs

    @staticmethod
    def _candidate_from_row(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["reasons"] = json.loads(data.get("reasons") or "[]")
        data["risk_flags"] = json.loads(data.get("risk_flags") or "[]")
        data["payload"] = json.loads(data.get("payload") or "{}")
        return data
