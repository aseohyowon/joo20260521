from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any

import requests

from config import Settings


class KISAPIError(RuntimeError):
    pass


@dataclass
class Token:
    access_token: str
    expires_at: datetime


class KISClient:
    REAL_BASE_URL = "https://openapi.koreainvestment.com:9443"
    PAPER_BASE_URL = "https://openapivts.koreainvestment.com:29443"

    def __init__(self, settings: Settings, timeout: int = 10) -> None:
        self.settings = settings
        self.timeout = timeout
        self.base_url = self.PAPER_BASE_URL if settings.is_paper else self.REAL_BASE_URL
        self._token: Token | None = None
        self.token_cache_path = Path(".kis_token_cache.json")

    def _request(self, method: str, path: str, *, headers: dict[str, str] | None = None, **kwargs: Any) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        response = requests.request(method, url, headers=headers, timeout=self.timeout, **kwargs)
        try:
            data = response.json()
        except ValueError as exc:
            raise KISAPIError(f"KIS returned non-JSON response: HTTP {response.status_code}") from exc
        if response.status_code >= 400:
            raise KISAPIError(f"KIS HTTP {response.status_code}: {data}")
        if str(data.get("rt_cd", "0")) not in {"0", ""}:
            raise KISAPIError(f"KIS error {data.get('msg_cd')}: {data.get('msg1')}")
        return data

    def get_access_token(self) -> str:
        if self._token and datetime.now() < self._token.expires_at:
            return self._token.access_token
        cached = self._load_cached_token()
        if cached and datetime.now() < cached.expires_at:
            self._token = cached
            return cached.access_token
        payload = {
            "grant_type": "client_credentials",
            "appkey": self.settings.kis_app_key,
            "appsecret": self.settings.kis_app_secret,
        }
        data = self._request("POST", "/oauth2/tokenP", json=payload)
        access_token = data["access_token"]
        expires_in = int(data.get("expires_in", 60 * 60 * 24))
        self._token = Token(access_token, datetime.now() + timedelta(seconds=expires_in - 60))
        self._save_cached_token(self._token)
        return access_token

    def _load_cached_token(self) -> Token | None:
        if not self.token_cache_path.exists():
            return None
        try:
            data = json.loads(self.token_cache_path.read_text(encoding="utf-8"))
            if data.get("app_key") != self.settings.kis_app_key or data.get("kis_env") != self.settings.kis_env:
                return None
            return Token(data["access_token"], datetime.fromisoformat(data["expires_at"]))
        except Exception:
            return None

    def _save_cached_token(self, token: Token) -> None:
        data = {
            "app_key": self.settings.kis_app_key,
            "kis_env": self.settings.kis_env,
            "access_token": token.access_token,
            "expires_at": token.expires_at.isoformat(),
        }
        self.token_cache_path.write_text(json.dumps(data), encoding="utf-8")

    def _headers(self, tr_id: str, *, include_hash: bool = False, body: dict[str, Any] | None = None) -> dict[str, str]:
        headers = {
            "content-type": "application/json; charset=utf-8",
            "authorization": f"Bearer {self.get_access_token()}",
            "appkey": self.settings.kis_app_key,
            "appsecret": self.settings.kis_app_secret,
            "tr_id": tr_id,
            "custtype": "P",
        }
        if include_hash and body is not None:
            headers["hashkey"] = self.create_hashkey(body)
        return headers

    def create_hashkey(self, body: dict[str, Any]) -> str:
        data = self._request(
            "POST",
            "/uapi/hashkey",
            headers={
                "content-type": "application/json; charset=utf-8",
                "appkey": self.settings.kis_app_key,
                "appsecret": self.settings.kis_app_secret,
            },
            json=body,
        )
        return data["HASH"]

    def get_price(self, symbol: str) -> dict[str, Any]:
        params = {"fid_cond_mrkt_div_code": "J", "fid_input_iscd": symbol}
        return self._request(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-price",
            headers=self._headers("FHKST01010100"),
            params=params,
        )

    def get_daily_prices(self, symbol: str, start_date: str, end_date: str, period: str = "D") -> list[dict[str, Any]]:
        params = {
            "FID_COND_MRKT_DIV_CODE": "J",
            "FID_INPUT_ISCD": symbol,
            "FID_INPUT_DATE_1": start_date,
            "FID_INPUT_DATE_2": end_date,
            "FID_PERIOD_DIV_CODE": period,
            "FID_ORG_ADJ_PRC": "0",
        }
        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
            headers=self._headers("FHKST03010100"),
            params=params,
        )
        rows = data.get("output2", [])
        return sorted(rows, key=lambda item: item.get("stck_bsop_date", ""))

    def get_balance(self) -> dict[str, Any]:
        tr_id = "VTTC8434R" if self.settings.is_paper else "TTTC8434R"
        params = {
            "CANO": self.settings.kis_account_no,
            "ACNT_PRDT_CD": self.settings.kis_account_product_code,
            "AFHR_FLPR_YN": "N",
            "OFL_YN": "",
            "INQR_DVSN": "02",
            "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N",
            "FNCG_AMT_AUTO_RDPT_YN": "N",
            "PRCS_DVSN": "01",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }
        return self._request(
            "GET",
            "/uapi/domestic-stock/v1/trading/inquire-balance",
            headers=self._headers(tr_id),
            params=params,
        )

    def place_order(self, side: str, symbol: str, quantity: int, order_type: str, price: int = 0) -> dict[str, Any]:
        if self.settings.safe_mode:
            return {
                "safe_mode": True,
                "message": "SAFE_MODE=True; KIS order API was not called.",
                "side": side,
                "symbol": symbol,
                "quantity": quantity,
                "order_type": order_type,
                "price": price,
            }
        if not self.settings.can_place_real_orders and not self.settings.is_paper:
            raise KISAPIError("Real orders require KIS_ENV=real and SAFE_MODE=False.")

        tr_id_map = {
            ("paper", "buy"): "VTTC0802U",
            ("paper", "sell"): "VTTC0801U",
            ("real", "buy"): "TTTC0802U",
            ("real", "sell"): "TTTC0801U",
        }
        ord_dvsn = "01" if order_type == "market" else "00"
        order_price = "0" if order_type == "market" else str(price)
        body = {
            "CANO": self.settings.kis_account_no,
            "ACNT_PRDT_CD": self.settings.kis_account_product_code,
            "PDNO": symbol,
            "ORD_DVSN": ord_dvsn,
            "ORD_QTY": str(quantity),
            "ORD_UNPR": order_price,
        }
        tr_id = tr_id_map[(self.settings.kis_env, side)]
        return self._request(
            "POST",
            "/uapi/domestic-stock/v1/trading/order-cash",
            headers=self._headers(tr_id, include_hash=True, body=body),
            json=body,
        )
