"""Collect allowlisted A-share disclosures from enabled Tushare/AkShare sources."""
import argparse
import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import re
import sys

import httpx

from app.core.config import settings
from app.schemas.institutional import Record
from app.services import institutional_store as store, research_center_finance as finance

TS_URL = "https://api.tushare.pro"


def parse_date(value):
    string = str(value)
    return datetime.strptime(string, "%Y%m%d").date() if re.fullmatch(r"\d{8}", string) else date.fromisoformat(string[:10])


async def query(client, endpoint, ticker, **params):
    response = await client.post(TS_URL, json={"api_name": endpoint, "token": settings.tushare_token,
                                              "params": {"ts_code": ticker, **params}, "fields": ""})
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != 0:
        print(f"Tushare {endpoint}: source code {payload.get('code')!r}", file=sys.stderr)
        return []
    if not payload.get("data"):
        return []
    return [dict(zip(payload["data"]["fields"], item, strict=True)) for item in payload["data"]["items"]]


def rows_for(code, endpoint, rows):
    url = "https://tushare.pro/document/2"
    datasets = {"top10_floatholders": "ownership", "pledge_stat": "pledges", "share_float": "lockups"}
    for item in rows:
        known = parse_date(item["ann_date"]) if item.get("ann_date") else None
        period = parse_date(item["end_date"]) if item.get("end_date") else None
        event = parse_date(item["float_date"]) if item.get("float_date") else None
        # Pledge aggregate has no announcement timestamp. Use acquisition time, not reporting period.
        stamp = finance.date_available("CN", known) if known else datetime.now(timezone.utc)
        if stamp is None or stamp > datetime.now(timezone.utc):
            continue
        fields = {"hold_amount": "shares", "hold_float_ratio": "float_fraction", "pledge_ratio": "risk_fraction",
                  "float_share": "unlock_shares"}
        values = {}
        for field, key in fields.items():
            raw = finance.num(item.get(field))
            if raw is not None:
                values[key] = raw / 100 if key.endswith("fraction") else raw
        if endpoint == "share_float" and (ratio := finance.num(item.get("float_ratio"))) is not None:
            values["total_shares_fraction"] = ratio / 100
        name = str(item.get("holder_name") or item.get("share_type") or endpoint)
        identifier = sha256(f"{endpoint}:{name}:{period}:{event}".encode()).hexdigest()
        yield Record(dataset=datasets[endpoint], scope=f"CN:{code}", source="tushare", url=url,
                     available_at=stamp, record_id=identifier, name=name[:160], numbers=values, period=period, event_date=event)


def segment_rows(code, rows, dimension, observed_at):
    for row in rows:
        name = str(row.get("bz_item") or "").strip()
        if not name or not row.get("end_date"):
            continue
        period = parse_date(row["end_date"])
        currency = {"CNY": "CNY", "人民币": "CNY", "USD": "USD", "美元": "USD", "HKD": "HKD", "港元": "HKD"}.get(row.get("curr_type"))
        values = {key: value for field, key in (("bz_sales", "revenue"), ("bz_cost", "cost_of_revenue"))
                  if (value := finance.num(row.get(field))) is not None}
        if values.get("revenue", 0) > 0 and "cost_of_revenue" in values:
            values["gross_margin_pct"] = (1 - values["cost_of_revenue"] / values["revenue"]) * 100
        if not values:
            continue
        labels = {"dimension": dimension, "availability": "collection_time"}
        if dimension == "geography" and name in {"海外", "境外", "国外", "中国境外"}:
            labels["exposure"] = "overseas"
        identifier = sha256(f"{dimension}:{period}:{name}:{currency}".encode()).hexdigest()
        yield Record(dataset="segments", scope=f"CN:{code}", source="tushare", url="https://tushare.pro/document/2?doc_id=81",
                     available_at=observed_at, record_id=identifier, name=name[:160], period=period,
                     currency=currency, numbers=values, labels=labels)


def akshare_lockups(code):
    import akshare

    frame = akshare.stock_restricted_release_detail_em(symbol=code)
    now = datetime.now(timezone.utc)
    for row in frame.to_dict("records"):
        day = parse_date(row["解禁时间"])
        shares = finance.num(row.get("实际解禁数量"))
        amount = finance.num(row.get("占流通市值比例"))
        numbers = {"unlock_shares": shares} if shares is not None else {}
        if amount is not None and 0 <= amount <= Decimal(100):
            numbers["float_fraction"] = amount / 100
        yield Record(dataset="lockups", scope=f"CN:{code}", source="akshare", url="https://data.eastmoney.com/dxf/",
                     available_at=now, record_id=f"release-{day}", name="限售解禁明细", event_date=day, numbers=numbers)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols", nargs="+")
    args = parser.parse_args()
    if len(args.symbols) > 50:
        parser.error("At most 50 stocks per run")
    enabled = set(store.approved())
    if not enabled.intersection({"tushare", "akshare"}):
        parser.error("Enable the permitted source in RESEARCH_CENTER_SOURCES")
    if enabled.intersection({"tushare", "akshare"}) == {"tushare"} and not settings.tushare_token:
        parser.error("Configure TUSHARE_TOKEN for the approved Tushare source")
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        for raw in dict.fromkeys(args.symbols):
            code = finance.code_for("CN", raw)
            suffix = "BJ" if code.startswith(("4", "8", "920")) else "SH" if code.startswith("6") else "SZ"
            if "tushare" in enabled and settings.tushare_token:
                ticker = f"{code}.{suffix}"
                for endpoint in ("top10_floatholders", "pledge_stat", "share_float"):
                    for row in rows_for(code, endpoint, await query(client, endpoint, ticker)):
                        print(row.model_dump_json())
                for type_, dimension in (("P", "product"), ("D", "geography")):
                    rows = await query(client, "fina_mainbz", ticker, type=type_)
                    for row in segment_rows(code, rows, dimension, datetime.now(timezone.utc)):
                        print(row.model_dump_json())
            if "akshare" in enabled:
                for row in await asyncio.to_thread(lambda: list(akshare_lockups(code))):
                    print(row.model_dump_json())


if __name__ == "__main__":
    asyncio.run(main())
