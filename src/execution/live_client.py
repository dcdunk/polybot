from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from py_clob_client.client import ClobClient
from py_clob_client.clob_types import ApiCreds, OrderArgs, OrderType

from config.settings import Settings
from src.core.enums import Side
from src.core.exceptions import OrderError

logger = logging.getLogger(__name__)


@dataclass
class LiveOrderResult:
    accepted: bool
    order_id: str | None = None
    status: str = ""
    fill_price: float | None = None
    fill_size: float | None = None
    raw: dict[str, Any] | None = None
    message: str = ""


class LiveClient:
    """Thin async wrapper around py-clob-client for live order submission."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: ClobClient | None = None
        self._lock = asyncio.Lock()

    async def preflight(self) -> dict[str, Any]:
        """Validate credentials and connectivity before live trading starts."""
        client = await self._ensure_client()
        try:
            address = await asyncio.to_thread(client.get_address)
            allowance = await asyncio.to_thread(client.get_balance_allowance)
            return {
                "address": address,
                "allowance": allowance,
            }
        except Exception as exc:  # pragma: no cover - defensive
            raise OrderError(f"Live preflight failed: {exc}") from exc

    async def place_limit_order_fok(
        self,
        *,
        token_id: str,
        side: Side,
        size: float,
        limit_price: float,
    ) -> LiveOrderResult:
        if self.settings.live_order_type.upper() != "FOK":
            raise OrderError("Only FOK live order type is supported")
        if size <= 0:
            raise OrderError("Order size must be > 0")
        if limit_price <= 0:
            raise OrderError("Limit price must be > 0")

        client = await self._ensure_client()

        try:
            order_args = OrderArgs(
                token_id=token_id,
                price=float(limit_price),
                size=float(size),
                side=side.value,
            )
            signed = await asyncio.to_thread(client.create_order, order_args)
            response = await asyncio.to_thread(
                client.post_order,
                signed,
                OrderType.FOK,
                False,
            )
        except Exception as exc:
            raise OrderError(f"Live order placement failed: {exc}") from exc

        return self._parse_order_response(response)

    async def get_order(self, order_id: str) -> LiveOrderResult:
        if not order_id:
            raise OrderError("order_id is required")
        client = await self._ensure_client()
        try:
            response = await asyncio.to_thread(client.get_order, order_id)
        except Exception as exc:
            raise OrderError(f"Failed to fetch live order {order_id}: {exc}") from exc
        return self._parse_order_response(response)

    async def _ensure_client(self) -> ClobClient:
        async with self._lock:
            if self._client is not None:
                return self._client

            if not self.settings.private_key:
                raise OrderError("POLY_PRIVATE_KEY is required for live execution")

            creds: ApiCreds | None = None
            has_level2 = bool(
                self.settings.api_key
                and self.settings.api_secret
                and self.settings.api_passphrase
            )
            if has_level2:
                creds = ApiCreds(
                    api_key=self.settings.api_key,
                    api_secret=self.settings.api_secret,
                    api_passphrase=self.settings.api_passphrase,
                )

            client = ClobClient(
                host=self.settings.clob_url,
                chain_id=self.settings.chain_id,
                key=self.settings.private_key,
                creds=creds,
            )

            if creds is None:
                if not self.settings.live_allow_api_derive:
                    raise OrderError(
                        "Missing POLY_API_KEY/POLY_API_SECRET/POLY_API_PASSPHRASE "
                        "and POLY_LIVE_ALLOW_API_DERIVE is false",
                    )
                try:
                    derived = await asyncio.to_thread(client.derive_api_key)
                    await asyncio.to_thread(client.set_api_creds, derived)
                except Exception as exc:
                    raise OrderError(f"Failed to derive API credentials: {exc}") from exc

            self._client = client
            return self._client

    @classmethod
    def _parse_order_response(cls, response: Any) -> LiveOrderResult:
        payload = cls._coerce_payload(response)
        status = str(
            cls._pick(payload, ("status", "state", "orderStatus", "order_status"), "")
        )
        message = str(cls._pick(payload, ("message", "error", "reason"), ""))
        order_id = cls._pick_str(payload, ("orderID", "orderId", "id", "order_id"))
        fill_price = cls._pick_float(
            payload,
            ("avgPrice", "averagePrice", "average_price", "avg_price", "price"),
        )
        fill_size = cls._pick_float(
            payload,
            ("sizeMatched", "size_matched", "filledSize", "filled_size", "size"),
        )

        accepted_flag = cls._pick(payload, ("success", "accepted"), None)
        if isinstance(accepted_flag, bool):
            accepted = accepted_flag
        else:
            rejected_statuses = {"rejected", "failed", "cancelled", "canceled", "expired"}
            accepted = status.lower() not in rejected_statuses

        return LiveOrderResult(
            accepted=accepted,
            order_id=order_id,
            status=status,
            fill_price=fill_price,
            fill_size=fill_size,
            raw=payload,
            message=message,
        )

    @staticmethod
    def _coerce_payload(response: Any) -> dict[str, Any]:
        if isinstance(response, dict):
            return response
        if isinstance(response, str):
            return {"message": response}
        return {"raw": response}

    @classmethod
    def _pick(cls, payload: dict[str, Any], keys: tuple[str, ...], default: Any) -> Any:
        for key in keys:
            if key in payload and payload[key] not in (None, ""):
                return payload[key]
        nested = cls._first_nested_dict(payload)
        if nested is not None:
            for key in keys:
                if key in nested and nested[key] not in (None, ""):
                    return nested[key]
        return default

    @classmethod
    def _pick_float(cls, payload: dict[str, Any], keys: tuple[str, ...]) -> float | None:
        value = cls._pick(payload, keys, None)
        try:
            if value is None:
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _pick_str(cls, payload: dict[str, Any], keys: tuple[str, ...]) -> str | None:
        value = cls._pick(payload, keys, None)
        if value in (None, ""):
            return None
        return str(value)

    @staticmethod
    def _first_nested_dict(payload: dict[str, Any]) -> dict[str, Any] | None:
        for key in ("order", "result", "data"):
            value = payload.get(key)
            if isinstance(value, dict):
                return value
        return None
