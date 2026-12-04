"""Typed-entry DataFrame access to Trade Dashboard data."""
from urllib.parse import quote, urlsplit

import httpx
import pandas as pd


class Terminal:
    def __init__(self, base_url, *, token=None, timeout=20):
        url = urlsplit(base_url)
        local = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        if not (local or url.scheme == "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("Use an HTTPS Trade Dashboard origin or a local preview")
        self.client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, follow_redirects=False,
                                   headers={"Authorization": f"Bearer {token}"} if token else {})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.client.close()

    def _get(self, path, **params):
        response = self.client.get(path, params={key: value for key, value in params.items() if value is not None})
        response.raise_for_status()
        return response.json()

    def get_bars(self, symbol, market="US", timeframe="1D", count=390, adjustment=None):
        data = self._get("/api/market/series", symbol=symbol, market=market, timeframe=timeframe,
                         count=count, adjustment=adjustment)
        frame = pd.DataFrame(data["bars"])
        if "timestamp" in frame:
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
            frame.set_index("timestamp", inplace=True)
        frame.attrs.update({key: value for key, value in data.items() if key != "bars"})
        return frame

    def get_edb(self, code, *, start=None, end=None, as_of=None):
        data = self._get(f"/api/v1/institutional/edb/{quote(code, safe='')}", start=start, end=end, as_of=as_of)
        frame = pd.DataFrame(data["points"])
        if "period_start" in frame:
            frame["period_start"] = pd.to_datetime(frame["period_start"])
            frame.set_index("period_start", inplace=True)
        frame.attrs.update(series=data["series"], coverage=data.get("coverage"))
        return frame

    def get_financials(self, symbol, market="US", *, statement="income", period="quarter", limit=None):
        path = f"/api/v1/research-center/instruments/{quote(market, safe='')}/{quote(symbol, safe='')}/financials"
        data = self._get(path, statement=statement, period=period, limit=limit)
        frame = pd.DataFrame([row for item in data["periods"] for row in item["observations"]])
        if "period_end" in frame:
            frame["period_end"] = pd.to_datetime(frame["period_end"])
            frame.set_index(["period_end", "metric_id"], inplace=True)
        frame.attrs.update(coverage=data.get("coverage"), statement=statement, period=period)
        return frame

    def get_consensus(self, symbol, market="US", *, as_of=None):
        path = f"/api/v1/institutional/instruments/{quote(market, safe='')}/{quote(symbol, safe='')}/consensus"
        data = self._get(path, as_of=as_of)
        rows = [{**{key: value for key, value in item.items() if key != "readings"}, "metric": metric, **reading}
                for item in data["years"] for metric, reading in item["readings"].items() if reading]
        frame = pd.DataFrame(rows)
        if "period" in frame:
            frame["period"] = pd.to_datetime(frame["period"])
            frame.set_index(["period", "metric"], inplace=True)
        frame.attrs.update(revisions_30d=data["revisions_30d"], surprise=data["surprise"])
        return frame
