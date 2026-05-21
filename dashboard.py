from __future__ import annotations

from datetime import datetime, date
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import uvicorn

from config import load_settings
from database import Database
from kis_api import KISClient
from strategy import STRATEGY_NAME


BASE_DIR = Path(__file__).resolve().parent
CACHE_TTL_SECONDS = 60

settings = load_settings()
db = Database(settings.db_path)
kis = KISClient(settings)

app = FastAPI(title="Stock Bot Dashboard")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "dashboard.html")


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    user_id = _resolve_user_id()
    account = _get_account_snapshot()
    strategy_status = _get_strategy_status(user_id)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "safe_mode": settings.safe_mode,
        "kis_env": settings.kis_env,
        "account": account["summary"],
        "holdings": account["holdings"],
        "orders_today": _get_orders_today(user_id),
        "strategy": strategy_status,
        "candidates": _get_candidates_with_signal(user_id),
        "logs": _get_recent_logs(),
    }


def _resolve_user_id() -> int:
    if settings.telegram_allowed_user_ids:
        return sorted(settings.telegram_allowed_user_ids)[0]
    with db.connect() as conn:
        row = conn.execute(
            """
            SELECT user_id FROM (
                SELECT user_id, MAX(created_at) AS latest FROM candidates GROUP BY user_id
                UNION ALL
                SELECT user_id, MAX(created_at) AS latest FROM order_logs GROUP BY user_id
                UNION ALL
                SELECT user_id, MAX(updated_at) AS latest FROM strategy_status GROUP BY user_id
                UNION ALL
                SELECT user_id, MAX(created_at) AS latest FROM app_logs WHERE user_id IS NOT NULL GROUP BY user_id
            )
            ORDER BY latest DESC LIMIT 1
            """
        ).fetchone()
    return int(row["user_id"]) if row else 0


def _get_account_snapshot() -> dict[str, Any]:
    cached = db.get_cache("account_snapshot")
    if cached and _cache_age_seconds(cached.get("_updated_at")) < CACHE_TTL_SECONDS:
        return cached
    try:
        raw = kis.get_balance()
        snapshot = _parse_balance(raw)
        db.set_cache("account_snapshot", snapshot)
        return snapshot
    except Exception as exc:
        db.log_app_event("api_error", f"dashboard balance fetch failed: {exc}")
        if cached:
            cached["stale"] = True
            cached["error"] = str(exc)
            return cached
        return {
            "summary": {
                "cash": 0,
                "total_value": 0,
                "total_profit": 0,
                "profit_rate": 0,
                "safe_mode": settings.safe_mode,
                "error": str(exc),
            },
            "holdings": [],
        }


def _parse_balance(raw: dict[str, Any]) -> dict[str, Any]:
    holdings_raw = raw.get("output1", [])
    summary_raw = raw.get("output2", [{}])[0] if raw.get("output2") else {}
    holdings = []
    total_cost = 0
    total_value_from_rows = 0
    total_profit_from_rows = 0
    for item in holdings_raw:
        qty = _to_int(item.get("hldg_qty"))
        if qty <= 0:
            continue
        avg_price = _to_int(item.get("pchs_avg_pric") or item.get("pchs_avg_prc"))
        current_price = _to_int(item.get("prpr") or item.get("stck_prpr") or item.get("now_pric"))
        eval_amount = _to_int(item.get("evlu_amt")) or current_price * qty
        profit = _to_int(item.get("evlu_pfls_amt")) or eval_amount - avg_price * qty
        profit_rate = _to_float(item.get("evlu_pfls_rt"))
        if profit_rate == 0 and avg_price > 0:
            profit_rate = (current_price - avg_price) / avg_price * 100
        total_cost += avg_price * qty
        total_value_from_rows += eval_amount
        total_profit_from_rows += profit
        holdings.append(
            {
                "symbol": item.get("pdno", ""),
                "name": item.get("prdt_name", ""),
                "quantity": qty,
                "avg_price": avg_price,
                "current_price": current_price,
                "profit": profit,
                "profit_rate": profit_rate,
            }
        )

    total_value = (
        _to_int(summary_raw.get("tot_evlu_amt"))
        or _to_int(summary_raw.get("nass_amt"))
        or _to_int(summary_raw.get("scts_evlu_amt"))
        or total_value_from_rows
    )
    total_profit = (
        _to_int(summary_raw.get("evlu_pfls_smtl_amt"))
        or _to_int(summary_raw.get("tot_evlu_pfls_amt"))
        or total_profit_from_rows
    )
    profit_rate = _to_float(summary_raw.get("evlu_pfls_rt"))
    if profit_rate == 0 and total_cost > 0:
        profit_rate = total_profit / total_cost * 100
    cash = (
        _to_int(summary_raw.get("dnca_tot_amt"))
        or _to_int(summary_raw.get("ord_psbl_cash"))
        or _to_int(summary_raw.get("nxdy_excc_amt"))
    )
    return {
        "summary": {
            "cash": cash,
            "total_value": total_value,
            "total_profit": total_profit,
            "profit_rate": profit_rate,
            "safe_mode": settings.safe_mode,
        },
        "holdings": holdings,
    }


def _get_orders_today(user_id: int) -> list[dict[str, Any]]:
    start = date.today().isoformat()
    orders: list[dict[str, Any]] = []
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT created_at, symbol, side, quantity, price, status
            FROM pending_orders
            WHERE user_id = ? AND created_at >= ?
            ORDER BY created_at DESC
            LIMIT 30
            """,
            (user_id, start),
        ).fetchall()
        logs = conn.execute(
            """
            SELECT created_at, symbol, side, quantity, price, result
            FROM order_logs
            WHERE user_id = ? AND created_at >= ?
            ORDER BY created_at DESC
            LIMIT 30
            """,
            (user_id, start),
        ).fetchall()
    for row in rows:
        orders.append(
            {
                "time": row["created_at"],
                "symbol": row["symbol"],
                "side": row["side"],
                "quantity": row["quantity"],
                "price": row["price"],
                "status": row["status"],
            }
        )
    for row in logs:
        result = _json_loads(row["result"])
        status = "safe_mode" if result.get("safe_mode") else result.get("msg1") or "sent"
        orders.append(
            {
                "time": row["created_at"],
                "symbol": row["symbol"],
                "side": row["side"],
                "quantity": row["quantity"],
                "price": row["price"],
                "status": status,
            }
        )
    return sorted(orders, key=lambda item: item["time"], reverse=True)[:30]


def _get_strategy_status(user_id: int) -> dict[str, Any]:
    with db.connect() as conn:
        strategy = conn.execute(
            "SELECT enabled, updated_at FROM strategy_status WHERE user_id = ? AND strategy_name = ?",
            (user_id, STRATEGY_NAME),
        ).fetchone()
        last_scan = conn.execute(
            "SELECT MAX(created_at) AS last_scan FROM candidates WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return {
        "ma_cross_enabled": bool(strategy["enabled"]) if strategy else False,
        "strategy_updated_at": strategy["updated_at"] if strategy else None,
        "orders_today": db.count_orders_today(user_id),
        "daily_max_orders": settings.daily_max_orders,
        "daily_loss_limit": settings.daily_max_loss_rate,
        "last_scan_at": last_scan["last_scan"] if last_scan else None,
    }


def _get_candidates_with_signal(user_id: int) -> list[dict[str, Any]]:
    candidates = db.list_candidates(user_id, limit=20)
    with db.connect() as conn:
        signal_rows = conn.execute(
            """
            SELECT s1.symbol, s1.signal, s1.strength, s1.reason, s1.created_at
            FROM strategy_signals s1
            JOIN (
                SELECT symbol, MAX(created_at) AS latest
                FROM strategy_signals
                WHERE user_id = ?
                GROUP BY symbol
            ) latest
            ON s1.symbol = latest.symbol AND s1.created_at = latest.latest
            WHERE s1.user_id = ?
            """,
            (user_id, user_id),
        ).fetchall()
    signals = {row["symbol"]: dict(row) for row in signal_rows}
    result = []
    for item in candidates:
        result.append(
            {
                "symbol": item["symbol"],
                "name": item["name"],
                "score": item["score"],
                "category": item["category"],
                "reasons": item["reasons"],
                "signal": signals.get(item["symbol"], {}).get("signal", "없음"),
                "signal_reason": signals.get(item["symbol"], {}).get("reason", ""),
            }
        )
    return result


def _get_recent_logs() -> list[dict[str, Any]]:
    logs = db.list_app_logs(limit=20)
    with db.connect() as conn:
        order_rows = conn.execute(
            """
            SELECT created_at, symbol, side, quantity, result
            FROM order_logs
            ORDER BY created_at DESC
            LIMIT 10
            """
        ).fetchall()
    for row in order_rows:
        logs.append(
            {
                "created_at": row["created_at"],
                "event_type": "order_result",
                "message": f"{row['side']} {row['symbol']} {row['quantity']}주",
                "payload": _json_loads(row["result"]),
            }
        )
    return sorted(logs, key=lambda item: item["created_at"], reverse=True)[:30]


def _cache_age_seconds(updated_at: str | None) -> float:
    if not updated_at:
        return 999999
    try:
        return (datetime.now() - datetime.fromisoformat(updated_at)).total_seconds()
    except ValueError:
        return 999999


def _json_loads(value: str) -> dict[str, Any]:
    try:
        return json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}


def _to_int(value: object) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or "0"))
    except ValueError:
        return 0


def _to_float(value: object) -> float:
    try:
        return float(str(value).replace(",", "").strip() or "0")
    except ValueError:
        return 0.0


if __name__ == "__main__":
    uvicorn.run("dashboard:app", host="127.0.0.1", port=9999, reload=False)
