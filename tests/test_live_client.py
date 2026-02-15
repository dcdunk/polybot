from __future__ import annotations

import pytest

from config.settings import Settings
from src.core.enums import Side
from src.core.exceptions import OrderError
from src.execution.live_client import LiveClient


class _FakeClobClient:
    def __init__(self, host, chain_id=None, key=None, creds=None):  # noqa: ANN001
        self.host = host
        self.chain_id = chain_id
        self.key = key
        self.creds = creds
        self.created_args = None
        self.post_calls: list[tuple[object, object, object]] = []
        self.set_creds_calls = 0

    def derive_api_key(self):
        from py_clob_client.clob_types import ApiCreds

        return ApiCreds("derived_key", "derived_secret", "derived_passphrase")

    def set_api_creds(self, creds):  # noqa: ANN001
        self.creds = creds
        self.set_creds_calls += 1

    def get_address(self):
        return "0xabc"

    def get_balance_allowance(self):
        return {"balance": "100.0"}

    def create_order(self, order_args):  # noqa: ANN001
        self.created_args = order_args
        return {"signed": "order"}

    def post_order(self, order, orderType=None, post_only=False):  # noqa: ANN001
        self.post_calls.append((order, orderType, post_only))
        return {
            "success": True,
            "orderID": "order_123",
            "status": "filled",
            "avgPrice": "0.51",
            "sizeMatched": "3.0",
        }

    def get_order(self, order_id):  # noqa: ANN001
        return {
            "id": order_id,
            "status": "filled",
            "avgPrice": "0.51",
            "sizeMatched": "3.0",
        }


@pytest.mark.asyncio
async def test_live_client_requires_credentials_or_derive(monkeypatch):
    monkeypatch.setattr("src.execution.live_client.ClobClient", _FakeClobClient)
    settings = Settings(
        private_key="",
        live_allow_api_derive=False,
    )
    client = LiveClient(settings)

    with pytest.raises(OrderError, match="POLY_PRIVATE_KEY"):
        await client.preflight()


@pytest.mark.asyncio
async def test_live_client_maps_fok_order_request(monkeypatch):
    monkeypatch.setattr("src.execution.live_client.ClobClient", _FakeClobClient)
    settings = Settings(
        private_key="priv",
        api_key="key",
        api_secret="secret",
        api_passphrase="pass",
        live_order_type="FOK",
    )
    client = LiveClient(settings)
    await client.preflight()

    result = await client.place_limit_order_fok(
        token_id="tok_1",
        side=Side.BUY,
        size=3.0,
        limit_price=0.51,
    )

    assert result.accepted is True
    assert result.order_id == "order_123"
    assert result.fill_price == 0.51
    assert result.fill_size == 3.0


@pytest.mark.asyncio
async def test_live_client_converts_api_errors(monkeypatch):
    class _FailingClient(_FakeClobClient):
        def post_order(self, order, orderType=None, post_only=False):  # noqa: ANN001
            raise RuntimeError("boom")

    monkeypatch.setattr("src.execution.live_client.ClobClient", _FailingClient)
    settings = Settings(
        private_key="priv",
        api_key="key",
        api_secret="secret",
        api_passphrase="pass",
    )
    client = LiveClient(settings)

    with pytest.raises(OrderError, match="Live order placement failed"):
        await client.place_limit_order_fok(
            token_id="tok_1",
            side=Side.BUY,
            size=1.0,
            limit_price=0.50,
        )
