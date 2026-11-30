import asyncio
from io import BytesIO

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.api.routes import market
from app.core import database
from app.services import symbol_search as search


@pytest.fixture
def local_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "_db_path", lambda: str(tmp_path / "market.db"))
    monkeypatch.setattr(search, "_catalogs", ())
    search._local_stocks.cache_clear()
    with database.get_db() as conn:
        for table in search.TABLES.values():
            conn.execute(f"CREATE TABLE {table} (code TEXT, name TEXT, market TEXT)")
        conn.execute("INSERT INTO stock_list VALUES ('688561', '奇安信', 'SH')")
        conn.execute("INSERT INTO stock_list_hk VALUES ('1211', '比亚迪股份', 'HK')")
        conn.execute("INSERT INTO stock_list_us VALUES ('BRK-B', 'Berkshire Hathaway', 'US')")

    async def offline(_term):
        return []

    monkeypatch.setattr(search, "_eastmoney", offline)
    yield
    search._local_stocks.cache_clear()


def test_route_finds_partial_codes_names_and_aliases_with_local_fallback(local_catalog):
    app = FastAPI()
    app.include_router(market.router)
    with TestClient(app) as client:
        def suggest(query, market="ALL", limit=24):
            response = client.get("/api/market/symbols", params={"q": query, "market": market, "limit": limit})
            assert response.status_code == 200
            return [(row["market"], row["code"]) for row in response.json()]

        assert suggest("奇安", "CN") == [("CN", "688561")]
        assert suggest("68856", "CN") == [("CN", "688561")]
        assert suggest("比亚")[0] == ("CN", "002594")
        assert ("HK", "01211") in suggest("比亚")
        assert suggest("700", "HK")[0] == ("HK", "00700")
        assert suggest("Tencent", "HK")[0] == ("HK", "00700")
        assert suggest("brk-b", "US").count(("US", "BRK.B")) == 1
        assert suggest("＊", "CN") == []
        assert suggest("ＥＴＨＵＳＤＴ", "CRYPTO", 1) == [("CRYPTO", "ETH-USDT")]
        assert suggest("bitco", "CRYPTO", 1) == [("CRYPTO", "BTC-USD")]
        assert {item[0] for item in suggest("", limit=4)} == {"CN", "HK", "US", "CRYPTO"}
        assert client.get("/api/market/symbols", params={"market": "NYSE"}).status_code == 422
        assert client.get("/api/market/symbols", params={"limit": 51}).status_code == 422
        assert client.get("/api/market/search", params={"q": "奇安"}).json() == [
            {"market": "SH", "code": "688561", "name": "奇安信"},
        ]


@pytest.mark.asyncio
async def test_catalog_warms_once_and_retains_previous_rows_on_failure(local_catalog, monkeypatch):
    started = asyncio.Event()
    ready = asyncio.Event()
    calls = 0

    async def load(_client):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise httpx.ConnectError("unreachable")
        started.set()
        await ready.wait()
        return [search.SymbolSuggestion("MRAM", "Everspin Technologies", "US", "Nasdaq")]

    catalog = search._UpstreamCatalog("US", load)
    monkeypatch.setattr(search, "_catalogs", (catalog,))
    await search.search_symbols("", "ALL", 6)
    await started.wait()
    first = asyncio.create_task(search.search_symbols("eversp", "US", 5))
    second = asyncio.create_task(search.search_symbols("mram", "ALL", 5))
    ready.set()
    both = await asyncio.gather(first, second)
    assert [rows[0].code for rows in both] == ["MRAM", "MRAM"]
    assert calls == 1

    catalog.next_refresh = 0
    assert (await search.search_symbols("eversp", "US", 5))[0].code == "MRAM"
    await catalog.pending
    assert (await search.search_symbols("mram", "US", 5))[0].exchange == "Nasdaq"
    assert calls == 2


@pytest.mark.asyncio
async def test_exchange_loaders_return_supported_instruments():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["List of Securities"])
    sheet.append(["Updated"])
    sheet.append(["Stock Code", "Name of Securities", "Category"])
    sheet.append([9988, "ALIBABA", "Equity"])
    sheet.append(["13348", "Derivative name", "Derivative Warrants"])
    sheet.append(["03188", "CHINAAMC CSI 300", "Exchange Traded Products"])
    sheet.append([None, None, None])
    workbook_bytes = BytesIO()
    workbook.save(workbook_bytes)
    workbook.close()

    def transport(request):
        if request.url.host == "www.hkex.com.hk":
            return httpx.Response(200, content=workbook_bytes.getvalue())
        if request.url.host == "www.nasdaqtrader.com":
            return httpx.Response(200, text=(
                "Symbol|Security Name|Listing Exchange|Test Issue\n"
                "BRK-B|Berkshire Hathaway|N|N\nMRAM|Everspin Technologies|Q|N\n"
                "TEST|Test listing|Q|Y\n^|Bad symbol|Q|N\n"
            ))
        if request.url.host == "data-api.binance.vision":
            assert request.url.params["symbolStatus"] == "TRADING"
            return httpx.Response(200, json=[{"symbol": "ETHUSDT"}, {"symbol": "ETHBTC"}])
        if request.url.path == "/currencies":
            return httpx.Response(200, json=[{"id": "ARB", "name": "Arbitrum"}])
        return httpx.Response(200, json=[
            {"id": "ARB-USD", "base_currency": "ARB", "status": "online"},
            {"id": "ARB-USDT", "base_currency": "ARB", "status": "online"},
            {"id": "XYZ-USD", "base_currency": "XYZ", "status": "offline"},
            {"id": "BAD-USD", "base_currency": "BAD", "status": "online", "trading_disabled": True},
        ])

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        hk, us, coinbase, binance = await asyncio.gather(
            search._hkex(client), search._nasdaq(client), search._coinbase(client), search._binance(client),
        )
    assert [(row.code, row.name) for row in hk] == [("09988", "ALIBABA"), ("03188", "CHINAAMC CSI 300")]
    assert [(row.code, row.exchange) for row in us] == [("BRK.B", "NYSE"), ("MRAM", "Nasdaq")]
    assert [(row.code, row.name) for row in coinbase] == [("ARB-USD", "Arbitrum")]
    assert [(row.code, row.exchange) for row in binance] == [("ETH-USDT", "Binance")]
